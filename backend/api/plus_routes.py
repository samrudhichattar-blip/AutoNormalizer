"""
Drop-in router for the new features. In YOUR existing FastAPI app:

    from backend.api.plus_routes import router as plus_router
    app.include_router(plus_router)

All endpoints are stateless (schema + optional data in, JSON out), so they work with or without your PostgreSQL persistence layer.
"""
import csv
import io
from functools import lru_cache
from typing import List, Optional

import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from backend.ai.ai_features import IDLIKE, explain, name_tables, suggest_fds
from backend.ai.llm_client import OfflineClient, get_client
from backend.engine.data_tools import discover_keys, infer_types, verify_reconstruction
from backend.engine.er_diagram import DIALECTS, build_er, to_ddl, to_mermaid
from backend.engine.export import build_zip
from backend.engine.fd_engine import (FD, candidate_keys, project_fds, is_lossless,
    is_dependency_preserving, highest_normal_form, closure, second_nf_decompose, synthesize_3nf, bcnf_decompose)
from backend.engine.mvd_engine import MVD, decompose_4nf, discover_mvds, violations_4nf
from backend.engine.whatif import analyze, what_if

router = APIRouter(prefix="/plus", tags=["plus"])
MAX_ROWS, MAX_COLS = 20_000, 30


@lru_cache
def llm():
    return get_client()


class FDIn(BaseModel):
    lhs: List[str]
    rhs: List[str]


class MVDIn(BaseModel):
    lhs: List[str]
    rhs: List[str]


class ProfileIn(BaseModel):
    csv_text: str
    use_ai: bool = True


class AnalyzeIn(BaseModel):
    attributes: Optional[List[str]] = None
    fds: List[FDIn]
    csv_text: Optional[str] = None
    target: str = "3NF"                      # "1NF", "2NF", "3NF" or "BCNF"
    repeating_columns: List[str] = []
    value_delimiter: str = "|"
    use_ai: bool = True
    dialect: str = "postgresql"              # postgresql | mysql | oracle


class FourNFIn(BaseModel):
    attributes: Optional[List[str]] = None
    fds: List[FDIn] = []
    mvds: List[MVDIn]
    csv_text: Optional[str] = None
    use_ai: bool = True
    dialect: str = "postgresql"


class WhatIfIn(BaseModel):
    attributes: List[str]
    fds: List[FDIn]
    changes: List[dict]


def parse_csv(text):
    try:
        reader = csv.DictReader(io.StringIO(text.strip()))
        cols = [c.strip() for c in (reader.fieldnames or [])]
        rows = [{c.strip(): (v or "").strip() for c, v in r.items() if c is not None} for r, _ in zip(reader, range(MAX_ROWS + 1))]
    except csv.Error as e:
        raise HTTPException(400, f"could not read CSV: {e}")
    if len(cols) < 2 or not rows: raise HTTPException(400, "CSV needs a header row, at least 2 columns and 1 data row")
    if len(cols) != len(set(cols)): raise HTTPException(400, "duplicate column names")
    if len(cols) > MAX_COLS: raise HTTPException(400, f"at most {MAX_COLS} columns")
    if len(rows) > MAX_ROWS: raise HTTPException(400, f"at most {MAX_ROWS} rows")
    return cols, rows



def expand_first_nf(rows, columns, delimiter="|"):
    """Expand explicitly selected repeating-value columns into atomic rows.
    Selected columns are parallel repeating groups: each must have one value or
    the same number of values in a source row. One-value columns are broadcast.
    """
    if not delimiter or len(delimiter) > 5:
        raise HTTPException(400, "Use a delimiter between 1 and 5 characters.")
    if not columns:
        return rows, []
    def header_key(value):
        return re.sub(r"[^a-z0-9]", "", str(value).lower())
    actual_by_key = {header_key(name): name for name in rows[0]}
    resolved = []
    unknown = []
    for supplied in columns:
        actual = supplied if supplied in rows[0] else actual_by_key.get(header_key(supplied))
        if actual is None:
            unknown.append(supplied)
        else:
            resolved.append(actual)
    if unknown:
        available = ", ".join(rows[0].keys())
        raise HTTPException(400, f"Unknown repeating-group column(s): {', '.join(unknown)}. Available columns: {available}")
    columns = resolved
    if len(set(columns)) != len(columns):
        raise HTTPException(400, "Repeating-group columns must be unique.")
    expanded, notes = [], []
    for row_no, row in enumerate(rows, start=2):
        pieces = {}
        lengths = []
        for col in columns:
            vals = [v.strip() for v in str(row.get(col, "")).split(delimiter)]
            vals = [v for v in vals if v != ""]
            pieces[col] = vals
            if len(vals) > 1:
                lengths.append(len(vals))
        target = max(lengths, default=1)
        if any(len(v) not in (1, target) for v in pieces.values()):
            raise HTTPException(400, f"Row {row_no}: repeating columns must have one value or the same number of values.")
        if any(len(v) == 0 for v in pieces.values()):
            raise HTTPException(400, f"Row {row_no}: repeating-group values cannot be empty.")
        for i in range(target):
            new = dict(row)
            for col, vals in pieces.items():
                new[col] = vals[i] if len(vals) > 1 else vals[0]
            expanded.append(new)
        if target > 1:
            notes.append(f"Source row {row_no} expanded into {target} atomic rows.")
    return expanded, notes


def rows_to_csv(columns, rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()

def _fds(items, attrs):
    out = []
    for f in items:
        if not f.lhs or not f.rhs or not set(f.lhs) | set(f.rhs) <= set(attrs) or set(f.lhs) & set(f.rhs):
            raise HTTPException(400, f"invalid FD: {f.lhs} -> {f.rhs}")
        out.append(FD(f.lhs, f.rhs))
    return out


def _resolve(attributes, csv_text):
    rows = None
    if csv_text:
        cols, rows = parse_csv(csv_text)
        attributes = attributes or cols
    if not attributes: raise HTTPException(400, "give attributes or csv_text")
    if rows and not set(attributes) <= set(rows[0]): raise HTTPException(400, "attributes must be columns of the CSV")
    return list(dict.fromkeys(attributes)), rows


def _dialect(d):
    if d not in DIALECTS: raise HTTPException(400, f"dialect must be one of {sorted(DIALECTS)}")
    return d


def _package(attrs, fds, relations, rows, client, use_ai, dialect="postgresql"):  # client is already Offline when use_ai is False
    """Names + ER + DDL + reconstruction proof for a chosen decomposition."""
    relations = [frozenset(r) for r in sorted(relations, key=sorted)]
    types = infer_types(rows) if rows else {}
    draft = build_er(relations, fds)
    pks = [e["primary_key"] for e in draft["entities"]]
    named = name_tables(client, [sorted(r) for r in relations], pks)
    er = build_er(relations, fds, names=dict(enumerate(named["names"])), types=types)
    return {"table_names": named, "relations": [sorted(r) for r in relations], "er": er, "mermaid": to_mermaid(er), "ddl": to_ddl(er, dialect),
            "reconstruction": verify_reconstruction(rows, relations) if rows else None}


@router.post("/profile")
def profile(body: ProfileIn):
    """Profile CSVs locally; never block upload on an external AI/network request.

    FD suggestions are deterministic and checked against the uploaded rows.
    Optional AI is still available later for explanations and table naming.
    """
    cols, rows = parse_csv(body.csv_text)
    sug = suggest_fds(OfflineClient(), cols, rows)
    keys = sorted(discover_keys(rows, cols), key=lambda k: (len(k), -sum(bool(IDLIKE.search(c)) for c in k), sum(cols.index(c) for c in k)))[:8]
    return {"columns": cols, "row_count": len(rows), "types": infer_types(rows), "preview": rows[:5], "fd_suggestions": sug,
            "key_candidates": [{"columns": k, "recommended": i == 0} for i, k in enumerate(keys)]}


@router.post("/analyze")
def analyze_endpoint(body: AnalyzeIn, client=Depends(llm)):
    if body.target not in ("1NF", "2NF", "3NF", "BCNF"):
        raise HTTPException(400, "target must be 1NF, 2NF, 3NF or BCNF")
    _dialect(body.dialect)
    attrs, rows = _resolve(body.attributes, body.csv_text)
    fds = _fds(body.fds, attrs)
    # The guided workflow only computes the selected target; do not calculate both
    # 3NF and BCNF decompositions for every click.
    a = analyze(attrs, fds, include_decompositions=False)
    norm_steps = []
    normalized_csv = None

    # Detect whether the current schema already satisfies the requested level.
    # CSV cells are treated as atomic unless the user explicitly selects repeating
    # columns for the 1NF expansion workflow.
    nf_rank = {"1NF": 1, "2NF": 2, "3NF": 3, "BCNF": 4}
    detected_nf = a["normal_form"]
    already_satisfies = (
        (body.target == "1NF" and not body.repeating_columns)
        or (body.target != "1NF" and nf_rank.get(detected_nf, 1) >= nf_rank[body.target])
    )
    if already_satisfies:
        norm_steps.append(
            f"Already in {body.target}: the uploaded schema satisfies {detected_nf}. "
            "No decomposition was necessary; the original relation is preserved."
        )

    if already_satisfies:
        relations = [frozenset(attrs)]
    elif body.target == "1NF":
        if rows and body.repeating_columns:
            rows, norm_steps = expand_first_nf(rows, body.repeating_columns, body.value_delimiter)
            normalized_csv = rows_to_csv(attrs, rows)
            norm_steps.insert(0, f"Expanded repeating values in {', '.join(body.repeating_columns)} using delimiter {body.value_delimiter!r}.")
            if not any("expanded into" in x for x in norm_steps):
                norm_steps.append("No multi-value cells were found in the selected columns; data was already atomic.")
        else:
            norm_steps = ["CSV cells are treated as atomic values. Select columns containing repeated values (for example PhoneNumbers) to expand them into separate rows."]
        if rows and normalized_csv is None:
            normalized_csv = rows_to_csv(attrs, rows)
        relations = [frozenset(attrs)]
    elif body.target == "2NF":
        relations = second_nf_decompose(attrs, fds, norm_steps)
    elif body.target == "3NF":
        relations = synthesize_3nf(attrs, fds, norm_steps)
        preserved, lost = is_dependency_preserving(relations, fds)
        a["decomposition_3nf"] = {"relations": [sorted(r) for r in relations], "steps": norm_steps,
                                 "lossless": is_lossless(attrs, relations, fds),
                                 "dependency_preserving": preserved,
                                 "lost_dependencies": [f"{sorted(l)} -> {sorted(r)}" for l, r in lost]}
    else:
        relations = bcnf_decompose(attrs, fds, norm_steps)
        preserved, lost = is_dependency_preserving(relations, fds)
        a["decomposition_bcnf"] = {"relations": [sorted(r) for r in relations], "steps": norm_steps,
                                   "lossless": is_lossless(attrs, relations, fds),
                                   "dependency_preserving": preserved,
                                   "lost_dependencies": [f"{sorted(l)} -> {sorted(r)}" for l, r in lost]}
    c = client if body.use_ai else OfflineClient()
    if already_satisfies:
        explanation = {
            "source": "template", "model": None,
            "summary": f"The uploaded schema already satisfies {body.target} (detected: {detected_nf}). No decomposition was performed, so the original relation remains intact.",
            "violations": [], "decomposition": norm_steps,
            "viva_questions": ["How do we test whether a relation satisfies a normal form?", "Why should an already-normalized relation not be decomposed unnecessarily?"]
        }
    elif body.target in ("3NF", "BCNF"):
        explanation = explain(c, a, body.target)
    else:
        explanation = {
            "source": "template", "model": None,
            "summary": ("1NF keeps each field atomic. The CSV input is already represented as scalar cells; "
                        "inspect source data for packed lists or repeating groups.") if body.target == "1NF"
                       else "2NF removes partial dependencies of non-prime attributes on a proper subset of a candidate key.",
            "violations": [], "decomposition": norm_steps,
            "viva_questions": (["What is an atomic value?", "Why are repeating groups not allowed in 1NF?"] if body.target == "1NF"
                              else ["What is a partial dependency?", "Why must non-prime attributes depend on the whole candidate key?"])
        }
    out = {"analysis": a, "target": body.target, "detected_normal_form": detected_nf,
           "already_satisfies_target": already_satisfies,
           "normalization_status": (f"Already in {body.target}" if already_satisfies else f"Normalized to {body.target}"),
           "normalization_steps": norm_steps,
           **_package(attrs, fds, relations, rows, c, body.use_ai, body.dialect), "explanation": explanation}
    if normalized_csv is not None:
        out["normalized_csv"] = normalized_csv
        out["normalized_row_count"] = len(rows)
    if rows:
        out["mvd_candidates"] = discover_mvds(rows, attrs, fds)
    return out


@router.post("/4nf")
def fourth_nf(body: FourNFIn, client=Depends(llm)):
    attrs, rows = _resolve(body.attributes, body.csv_text)
    fds = _fds(body.fds, attrs)
    mvds = []
    for m in body.mvds:
        if (not m.lhs or not m.rhs or not (set(m.lhs) | set(m.rhs)) <= set(attrs)
                or set(m.lhs) & set(m.rhs)):
            raise HTTPException(400, f"invalid MVD: {m.lhs} ->> {m.rhs}")
        mvds.append(MVD(m.lhs, m.rhs))
    steps = []
    relations = decompose_4nf(attrs, fds, mvds, steps)
    c = client if body.use_ai else OfflineClient()
    return {"violations_before": [{"kind": k, "lhs": sorted(x), "rhs": sorted(y)} for k, x, y in violations_4nf(attrs, fds, mvds)],
            "steps": steps, "relations": [sorted(r) for r in relations], **_package(attrs, fds, relations, rows, c, body.use_ai, _dialect(body.dialect))}


@router.post("/whatif")
def whatif_endpoint(body: WhatIfIn):
    attrs = list(dict.fromkeys(body.attributes))
    try:
        return what_if(attrs, _fds(body.fds, attrs), body.changes)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))


class ERIn(BaseModel):
    relations: List[List[str]]
    fds: List[FDIn]
    names: Optional[List[str]] = None


@router.post("/er")
def er_endpoint(body: ERIn):
    attrs = sorted(set().union(*map(set, body.relations)))
    er = build_er([set(r) for r in body.relations], _fds(body.fds, attrs), names=dict(enumerate(body.names or [])))
    return {"er": er, "mermaid": to_mermaid(er), "ddl": to_ddl(er)}


IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")


class ExportIn(BaseModel):
    csv_text: str
    fds: List[FDIn] = []
    relations: List[List[str]]               # exactly what /analyze returned, so the export matches what the user saw
    names: List[str]
    dialect: str = "postgresql"


@router.post("/export")
def export_endpoint(body: ExportIn):
    """ZIP with one CSV per table and schema.sql (CREATE, INSERT, foreign keys). 409 if the data contradicts a primary key."""
    _dialect(body.dialect)
    cols, rows = parse_csv(body.csv_text)
    if len(body.names) != len(body.relations) or len(set(body.names)) != len(body.names) or not all(IDENT.match(n) for n in body.names):
        raise HTTPException(400, "names must be unique identifiers, one per relation")
    if not all(set(r) <= set(cols) and r for r in body.relations): raise HTTPException(400, "relations must use columns of the CSV")
    fds = _fds(body.fds, cols)
    rels = [frozenset(r) for r in body.relations]
    er = build_er(rels, fds, names=dict(enumerate(body.names)), types=infer_types(rows))
    data, conflicts = build_zip(er, rows, infer_types(rows), body.dialect, verify_reconstruction(rows, rels))
    if conflicts:
        raise HTTPException(409, {"message": "Your data contradicts a primary key, so the normalized tables cannot be loaded. Fix or remove the conflicting rows first.",
                                  "conflicts": conflicts})
    return Response(data, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="normalized_database.zip"'})


class VerifyIn(BaseModel):
    attributes: List[str]
    fds: List[FDIn]
    relations: List[List[str]]
    csv_text: Optional[str] = None


@router.post("/verify")
def verify_endpoint(body: VerifyIn):
    """Independent decomposition audit: coverage, chase lossless-join proof,
    projected-FD dependency preservation, per-table normal forms and optional data evidence."""
    attrs = list(dict.fromkeys(body.attributes))
    if not attrs or len(attrs) > MAX_COLS:
        raise HTTPException(400, f"provide 1 to {MAX_COLS} attributes")
    fds = _fds(body.fds, attrs)
    if not body.relations:
        raise HTTPException(400, "provide at least one relation")
    relations = []
    for rel in body.relations:
        if not rel or len(set(rel)) != len(rel) or not set(rel) <= set(attrs):
            raise HTTPException(400, f"invalid relation: {rel}")
        relations.append(frozenset(rel))
    covered = set().union(*relations)
    uncovered = sorted(set(attrs) - covered)
    # Project the given FDs onto each component, then test preservation using only
    # those projected dependencies (not the original global FD set).
    projected = []
    for rel in relations:
        projected.extend(project_fds(rel, fds))
    preserved, lost = is_dependency_preserving(relations, fds)
    # Independent iterative closure under the union of projected dependencies.
    lost_rules = []
    for lhs, rhs in fds:
        z = set(lhs)
        changed = True
        while changed:
            changed = False
            for pl, pr in projected:
                if pl <= z and not pr <= z:
                    z |= set(pr); changed = True
        if not set(rhs) <= z:
            lost_rules.append({"lhs": sorted(lhs), "rhs": sorted(rhs)})
    lossless = is_lossless(attrs, relations, fds)
    table_checks = []
    for rel in relations:
        pf = project_fds(rel, fds)
        table_checks.append({"relation": sorted(rel), "normal_form": highest_normal_form(rel, pf),
                             "candidate_keys": [sorted(k) for k in candidate_keys(rel, pf)],
                             "projected_fds": [{"lhs": sorted(l), "rhs": sorted(r)} for l, r in pf]})
    data_evidence = None
    if body.csv_text:
        cols, rows = parse_csv(body.csv_text)
        if set(attrs) - set(cols):
            raise HTTPException(400, "all attributes must be columns in csv_text")
        data_evidence = verify_reconstruction(rows, relations)
    checks = {
        "attribute_coverage": {"passed": not uncovered, "uncovered_attributes": uncovered},
        "lossless_join_chase": {"passed": bool(lossless), "method": "FD chase / tableau", "description": "The chase reaches a row containing only distinguished symbols." if lossless else "No all-distinguished row was reached by the chase."},
        "dependency_preservation": {"passed": not lost_rules, "lost_dependencies": lost_rules},
        "table_normal_forms": table_checks,
        "sample_data_reconstruction": data_evidence,
    }
    return {"passed": not uncovered and lossless and not lost_rules,
            "checks": checks,
            "summary": {"relations_checked": len(relations), "attributes": len(attrs),
                        "projected_fd_count": len(projected),
                        "warning": "Theoretical chase proof is based on the supplied FDs. Sample reconstruction is separate empirical evidence, not a substitute for the proof."}}


class AnomalyIn(BaseModel):
    csv_text: str
    fds: List[FDIn]


@router.post("/anomalies")
def anomalies_endpoint(body: AnomalyIn):
    """Show evidence-backed redundancy/update/delete/insert anomaly indicators."""
    from backend.engine.data_tools import fd_check
    cols, rows = parse_csv(body.csv_text)
    fds = _fds(body.fds, cols)
    findings = []
    for lhs, rhs in fds:
        for attr in sorted(rhs):
            evidence = fd_check(rows, lhs, [attr])
            if evidence["holds"]:
                # A repeated determinant with a single repeated fact indicates stored repetition.
                if evidence["repeated_groups"]:
                    findings.append({"dependency": {"lhs": sorted(lhs), "rhs": [attr]},
                        "status": "repeated_fact", "repeated_groups": evidence["repeated_groups"],
                        "support_rows": sum(x["rows"] for x in evidence["examples"]),
                        "evidence": "The same determinant occurs in multiple rows with the same dependent value.",
                        "risk": "Update anomaly: changing this fact may require updating several rows; deleting the last row may erase the fact."})
            else:
                findings.append({"dependency": {"lhs": sorted(lhs), "rhs": [attr]},
                    "status": "violated_in_data", "error_rate": evidence["error_rate"],
                    "counterexamples": evidence["examples"],
                    "evidence": "The selected dependency has conflicting dependent values for at least one determinant.",
                    "risk": "The rule is not supported by the current rows; do not treat it as a confirmed business constraint."})
    return {"row_count": len(rows), "findings": findings,
            "note": "These are risk indicators inferred from the supplied rows and selected FDs, not proof that a business anomaly will occur."}
