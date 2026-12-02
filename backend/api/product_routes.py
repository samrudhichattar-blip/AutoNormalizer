"""Auth, persistent projects, XLSX import, DB connectivity and guarded copilot endpoints."""
import os, re, json, hmac, base64, hashlib, secrets, sqlite3, time, io, csv
from pathlib import Path
from typing import Optional
from fastapi import APIRouter, HTTPException, Header
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api", tags=["accounts-workspaces"])
DATA_DIR = Path(os.getenv("AUTONORMALIZER_DATA_DIR", str(Path.home()/".autonormalizer")))
DB_PATH = DATA_DIR / "autonormalizer.sqlite3"
SECRET_PATH = DATA_DIR / "secret.key"
DATABASE_URL = (os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL") or os.getenv("AUTONORMALIZER_DATABASE_URL"))


class _PostgresConnection:
    """Small adapter so the existing route code can use SQLite-style ? params."""
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, params=()):
        return self.connection.execute(sql.replace("?", "%s"), params)

    def commit(self):
        self.connection.commit()

    def close(self):
        self.connection.close()


def using_postgres():
    return bool(DATABASE_URL)


def db():
    if using_postgres():
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("PostgreSQL storage requires psycopg[binary].") from exc
        conn = psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=10)
        wrapped = _PostgresConnection(conn)
        # Idempotent schema bootstrap. The checked-in SQL migration is also
        # provided for operators who prefer to run migrations manually.
        wrapped.execute("""CREATE TABLE IF NOT EXISTS users (
            id BIGSERIAL PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        wrapped.execute("""CREATE TABLE IF NOT EXISTS workspaces (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            data_json TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        wrapped.execute("CREATE INDEX IF NOT EXISTS idx_workspaces_user_updated ON workspaces(user_id, updated_at DESC)")
        wrapped.commit()
        return wrapped

    # SQLite remains the simple local-development option. Vercel must never
    # silently fall back to its ephemeral filesystem for persistent accounts.
    if os.getenv("VERCEL") == "1":
        raise RuntimeError("Persistent database is not configured. Add DATABASE_URL from a hosted PostgreSQL integration.")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    c=sqlite3.connect(DB_PATH, timeout=10); c.row_factory=sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,email TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,salt TEXT NOT NULL,created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    c.execute("CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,name TEXT NOT NULL,data_json TEXT NOT NULL,updated_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    c.commit(); return c


def secret():
    # Set this to a long random value in Vercel so tokens remain valid across
    # cold starts and deployment instances. Local development uses a file.
    configured = os.getenv("AUTONORMALIZER_SECRET_KEY") or os.getenv("SECRET_KEY")
    if configured:
        if len(configured.encode("utf-8")) < 32:
            raise RuntimeError("AUTONORMALIZER_SECRET_KEY must contain at least 32 characters.")
        return configured.encode("utf-8")
    if os.getenv("VERCEL") == "1":
        raise RuntimeError("AUTONORMALIZER_SECRET_KEY is required in the Vercel environment.")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not SECRET_PATH.exists():
        SECRET_PATH.write_bytes(secrets.token_bytes(32))
        try: SECRET_PATH.chmod(0o600)
        except OSError: pass
    return SECRET_PATH.read_bytes()

def hashpw(password, salt=None):
    if not isinstance(password,str) or not 10 <= len(password) <= 256: raise HTTPException(400,"Password must be 10–256 characters.")
    salt=salt or secrets.token_bytes(16)
    digest=hashlib.scrypt(password.encode(),salt=salt,n=2**14,r=8,p=1,dklen=32)
    return base64.urlsafe_b64encode(digest).decode(),base64.urlsafe_b64encode(salt).decode()
def token(uid):
    p=base64.urlsafe_b64encode(json.dumps({"uid":uid,"exp":int(time.time())+43200},separators=(",",":")).encode()).decode().rstrip("=")
    s=base64.urlsafe_b64encode(hmac.new(secret(),p.encode(),hashlib.sha256).digest()).decode().rstrip("=")
    return p+"."+s
def uid_from(auth):
    if not auth or not auth.lower().startswith("bearer "): raise HTTPException(401,"Sign in to continue.")
    try:
        p,s=auth.split(" ",1)[1].split(".",1)
        good=base64.urlsafe_b64encode(hmac.new(secret(),p.encode(),hashlib.sha256).digest()).decode().rstrip("=")
        if not hmac.compare_digest(s,good): raise ValueError()
        payload=json.loads(base64.urlsafe_b64decode(p+"="*((4-len(p)%4)%4)))
        if payload["exp"] < time.time(): raise ValueError()
        return int(payload["uid"])
    except Exception: raise HTTPException(401,"Session expired or invalid; sign in again.")
class Auth(BaseModel):
    email:str
    password:str
class Workspace(BaseModel):
    name:str=Field(min_length=1,max_length=100)
    data:dict=Field(default_factory=dict)
class Xlsx(BaseModel):
    content_base64:str
    sheet:Optional[str]=None
class DBConfig(BaseModel):
    engine:str
    host:str="localhost"
    port:Optional[int]=None
    database:str
    username:str
    password:str
    ssl:bool=True
class Copilot(BaseModel):
    question:str
    csv_text:Optional[str]=None
    context:dict=Field(default_factory=dict)

@router.post("/auth/signup")
def signup(x:Auth):
    email=x.email.strip().lower()
    if len(email)>254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+",email): raise HTTPException(400,"Enter a valid email address.")
    ph,salt=hashpw(x.password); c=db()
    try:
        if using_postgres():
            cur=c.execute("INSERT INTO users(email,password_hash,salt) VALUES(?,?,?) RETURNING id",(email,ph,salt))
            user_id=cur.fetchone()["id"]
        else:
            cur=c.execute("INSERT INTO users(email,password_hash,salt) VALUES(?,?,?)",(email,ph,salt))
            user_id=cur.lastrowid
        c.commit()
        return {"token":token(user_id),"user":{"id":user_id,"email":email}}
    except Exception as exc:
        if isinstance(exc, sqlite3.IntegrityError) or getattr(exc, "sqlstate", None) == "23505":
            raise HTTPException(409,"An account with this email already exists.")
        raise
    finally: c.close()
@router.post("/auth/login")
def login(x:Auth):
    email=x.email.strip().lower(); c=db(); row=c.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone(); c.close()
    if not row: raise HTTPException(401,"Email or password is incorrect.")
    try: got,_=hashpw(x.password,base64.urlsafe_b64decode(row["salt"]))
    except HTTPException: raise HTTPException(401,"Email or password is incorrect.")
    if not hmac.compare_digest(got,row["password_hash"]): raise HTTPException(401,"Email or password is incorrect.")
    return {"token":token(row["id"]),"user":{"id":row["id"],"email":row["email"]}}
@router.get("/auth/me")
def me(authorization:Optional[str]=Header(None)):
    uid=uid_from(authorization); c=db(); r=c.execute("SELECT id,email,CAST(created_at AS TEXT) AS created_at FROM users WHERE id=?",(uid,)).fetchone(); c.close()
    if not r: raise HTTPException(401,"Account not found.")
    return dict(r)
@router.get("/workspaces")
def list_workspaces(authorization:Optional[str]=Header(None)):
    uid=uid_from(authorization); c=db(); rs=c.execute("SELECT id,name,CAST(updated_at AS TEXT) AS updated_at FROM workspaces WHERE user_id=? ORDER BY updated_at DESC",(uid,)).fetchall(); c.close()
    return {"workspaces":[dict(r) for r in rs]}
@router.post("/workspaces")
def save_workspace(x:Workspace,authorization:Optional[str]=Header(None)):
    uid=uid_from(authorization); payload=json.dumps(x.data)
    if len(payload)>2_000_000: raise HTTPException(413,"Workspace data exceeds 2 MB.")
    c=db()
    if using_postgres():
        cur=c.execute("INSERT INTO workspaces(user_id,name,data_json) VALUES(?,?,?) RETURNING id",(uid,x.name.strip(),payload))
        wid=cur.fetchone()["id"]
    else:
        cur=c.execute("INSERT INTO workspaces(user_id,name,data_json) VALUES(?,?,?)",(uid,x.name.strip(),payload))
        wid=cur.lastrowid
    c.commit(); c.close()
    return {"id":wid,"name":x.name.strip(),"saved":True}
@router.get("/workspaces/{wid}")
def get_workspace(wid:int,authorization:Optional[str]=Header(None)):
    uid=uid_from(authorization); c=db(); r=c.execute("SELECT id,name,data_json,CAST(updated_at AS TEXT) AS updated_at FROM workspaces WHERE id=? AND user_id=?",(wid,uid)).fetchone(); c.close()
    if not r: raise HTTPException(404,"Workspace not found.")
    return {"id":r["id"],"name":r["name"],"data":json.loads(r["data_json"]),"updated_at":r["updated_at"]}
@router.put("/workspaces/{wid}")
def update_workspace(wid:int,x:Workspace,authorization:Optional[str]=Header(None)):
    uid=uid_from(authorization); payload=json.dumps(x.data)
    if len(payload)>2_000_000: raise HTTPException(413,"Workspace data exceeds 2 MB.")
    c=db(); cur=c.execute("UPDATE workspaces SET name=?,data_json=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND user_id=?",(x.name.strip(),payload,wid,uid)); c.commit(); c.close()
    if not cur.rowcount: raise HTTPException(404,"Workspace not found.")
    return {"id":wid,"name":x.name.strip(),"saved":True}
@router.delete("/workspaces/{wid}")
def delete_workspace(wid:int,authorization:Optional[str]=Header(None)):
    uid=uid_from(authorization); c=db(); cur=c.execute("DELETE FROM workspaces WHERE id=? AND user_id=?",(wid,uid)); c.commit(); c.close()
    if not cur.rowcount: raise HTTPException(404,"Workspace not found.")
    return {"deleted":True}
@router.post("/import/xlsx")
def import_xlsx(x:Xlsx):
    # Local demo import: workbook is parsed in memory and is not stored on the server.
    try: import openpyxl
    except ImportError: raise HTTPException(501,"Install openpyxl to import XLSX files.")
    try:
        raw=base64.b64decode(x.content_base64,validate=True)
        if len(raw)>15*1024*1024: raise HTTPException(413,"Workbook limit is 15 MB.")
        wb=openpyxl.load_workbook(io.BytesIO(raw),read_only=True,data_only=True)
        ws=wb[x.sheet] if x.sheet else wb[wb.sheetnames[0]]
        it=ws.iter_rows(values_only=True); hdr=next(it,None)
        if not hdr: raise HTTPException(400,"Sheet is empty.")
        headers=[str(v).strip() if v is not None else "" for v in hdr]
        if any(not h for h in headers) or len(set(headers))!=len(headers): raise HTTPException(400,"First row must contain unique non-empty column names.")
        if len(headers)>50: raise HTTPException(400,"Maximum 50 columns supported.")
        rows=[]
        for i,row in enumerate(it):
            if i>=20000: raise HTTPException(400,"Maximum 20,000 rows supported.")
            rows.append([str(row[j]) if j<len(row) and row[j] is not None else "" for j in range(len(headers))])
        out=io.StringIO(); w=csv.writer(out,lineterminator="\n"); w.writerow(headers); w.writerows(rows)
        return {"sheet":ws.title,"sheets":wb.sheetnames,"columns":headers,"row_count":len(rows),"csv_text":out.getvalue(),"preview":[dict(zip(headers,r)) for r in rows[:8]]}
    except HTTPException: raise
    except Exception as e: raise HTTPException(400,"Could not read workbook: "+str(e)[:160])
def connect(cfg):
    if cfg.engine=="postgresql":
        import psycopg
        return psycopg.connect(host=cfg.host,port=cfg.port or 5432,dbname=cfg.database,user=cfg.username,password=cfg.password,connect_timeout=5,sslmode="require" if cfg.ssl else "prefer")
    if cfg.engine=="mysql":
        import pymysql
        return pymysql.connect(host=cfg.host,port=cfg.port or 3306,database=cfg.database,user=cfg.username,password=cfg.password,connect_timeout=5,read_timeout=5,write_timeout=5,ssl={"ssl":{}} if cfg.ssl else None)
    raise HTTPException(400,"Engine must be postgresql or mysql.")
@router.post("/db/test")
def db_test(x:DBConfig):
    # Connection details are used only for this request and are never persisted.
    try:
        c=connect(x); cur=c.cursor(); cur.execute("SELECT version()" if x.engine=="postgresql" else "SELECT VERSION()"); version=cur.fetchone()[0]; c.close()
        return {"connected":True,"engine":x.engine,"version":str(version)}
    except ImportError: raise HTTPException(501,"Install database drivers: psycopg[binary] and pymysql.")
    except HTTPException: raise
    except Exception as e: raise HTTPException(400,"Connection failed: "+str(e)[:180])
@router.post("/db/query")
def db_query(payload:dict):
    x=DBConfig(**payload.get("connection",{})); sql=str(payload.get("sql","")).strip()
    if not re.match(r"(?is)^select\b",sql) or ";" in sql.rstrip(";") or "--" in sql or "/*" in sql:
        raise HTTPException(400,"Only one plain SELECT statement is allowed.")
    try:
        c=connect(x)
        if x.engine=="postgresql": c.execute("SET default_transaction_read_only = on")
        else: c.cursor().execute("SET SESSION TRANSACTION READ ONLY")
        cur=c.cursor(); cur.execute(sql); columns=[d.name if hasattr(d,"name") else d[0] for d in (cur.description or [])]; rows=cur.fetchmany(501); c.rollback(); c.close()
        return {"columns":columns,"rows":[list(r) for r in rows[:500]],"truncated":len(rows)>500}
    except ImportError: raise HTTPException(501,"Install database drivers.")
    except HTTPException: raise
    except Exception as e: raise HTTPException(400,"Query failed: "+str(e)[:180])
@router.post("/copilot")
def copilot(x:Copilot):
    """Dataset-aware, read-only schema copilot.

    The deterministic engine is the source of truth. Optional LLM wording is
    layered on top of those findings; normalization never depends on the LLM.
    """
    q = x.question.strip()
    if not q or len(q) > 2000:
        raise HTTPException(400, "Question must be 1–2000 characters.")

    answer = []
    actions = []
    findings = {}
    csv_rows = []
    columns = []

    if x.csv_text:
        try:
            reader = csv.DictReader(io.StringIO(x.csv_text))
            columns = [str(c).strip() for c in (reader.fieldnames or [])]
            if len(columns) < 2 or len(columns) != len(set(columns)):
                raise ValueError("CSV needs at least two unique column names.")
            csv_rows = [
                {c: (row.get(c) or "").strip() for c in columns}
                for row in reader
            ]
            if not csv_rows:
                raise ValueError("CSV has no data rows.")
            nulls = sum(not row[c] for row in csv_rows for c in columns)
            duplicates = len(csv_rows) - len({tuple(row[c] for c in columns) for row in csv_rows})
            findings["dataset"] = {
                "rows": len(csv_rows), "columns": columns,
                "empty_cells": nulls, "duplicate_rows": duplicates,
            }
            answer.append(
                f"Dataset: {len(csv_rows)} rows, {len(columns)} columns, "
                f"{nulls} empty cells, {duplicates} duplicate rows."
            )
            if nulls:
                actions.append({"type": "review_missing_values", "label": "Review missing values",
                                "validated": True, "requires_confirmation": True})
            if duplicates:
                actions.append({"type": "review_duplicates", "label": "Review duplicate rows",
                                "validated": True, "requires_confirmation": True})
        except Exception as exc:
            raise HTTPException(400, "CSV could not be analyzed: " + str(exc)[:180])

    # Read the exact FDs selected/entered in the Rules step. Never invent rules
    # from coincidental sample patterns and silently treat them as business facts.
    selected_fds = x.context.get("selectedDependencies", []) if isinstance(x.context, dict) else []
    if not isinstance(selected_fds, list):
        selected_fds = []
    valid_fds = []
    rejected_fds = []
    if columns:
        from backend.engine.fd_engine import FD
        for item in selected_fds:
            try:
                lhs = list(dict.fromkeys(item["lhs"]))
                rhs = list(dict.fromkeys(item["rhs"]))
                if (not lhs or not rhs or
                    not (set(lhs) | set(rhs)) <= set(columns) or
                    set(lhs) & set(rhs)):
                    raise ValueError()
                valid_fds.append(FD(lhs, rhs))
            except (KeyError, TypeError, ValueError):
                rejected_fds.append(item)

    if columns and valid_fds:
        from backend.engine.whatif import analyze as analyze_schema
        from backend.engine.fd_engine import (
            second_nf_decompose, synthesize_3nf, is_lossless,
            is_dependency_preserving, fmt
        )
        from backend.engine.data_tools import fd_check, verify_reconstruction

        schema = analyze_schema(columns, valid_fds, include_decompositions=False)
        findings["schema"] = schema
        key_text = " or ".join("{" + ", ".join(k) + "}" for k in schema["candidate_keys"]) or "not determined"
        answer.append("Functional dependencies selected in Rules: " +
                      "; ".join(f"{fmt(l)} → {fmt(r)}" for l, r in valid_fds) + ".")
        answer.append("Candidate key(s) under these dependencies: " + key_text + ".")
        answer.append("Detected highest normal form under the selected dependencies: " +
                      schema["normal_form"] + ".")

        if schema["violations"]:
            answer.append("Normal-form violations found by the engine:")
            for v in schema["violations"]:
                answer.append(
                    f"• {v['fd']}: {v['type']}. This violates {v['breaks']}."
                )
        else:
            answer.append(
                "The engine found no 2NF/3NF/BCNF violation under the selected dependencies."
            )

        fd_evidence = []
        for lhs, rhs in valid_fds:
            for attr in sorted(rhs):
                ev = fd_check(csv_rows, lhs, [attr]) if csv_rows else {"holds": None}
                fd_evidence.append({
                    "lhs": sorted(lhs), "rhs": [attr],
                    "holds_in_uploaded_rows": ev.get("holds"),
                    "conflicting_groups": ev.get("violating_groups", 0),
                    "examples": ev.get("examples", []),
                })
        findings["fd_evidence"] = fd_evidence

        # Provide real decompositions from the same deterministic engine.
        decompositions = {}
        for label, builder in (
            ("2NF", second_nf_decompose),
            ("3NF", synthesize_3nf),
        ):
            steps = []
            relations = builder(columns, valid_fds, steps)
            preserved, lost = is_dependency_preserving(relations, valid_fds)
            proof = {
                "relations": [sorted(r) for r in relations],
                "steps": steps,
                "lossless_by_chase": is_lossless(columns, relations, valid_fds),
                "dependency_preserving": preserved,
                "lost_dependencies": [f"{fmt(l)} → {fmt(r)}" for l, r in lost],
            }
            if csv_rows:
                proof["data_reconstruction"] = verify_reconstruction(csv_rows, relations)
            decompositions[label] = proof
        findings["decompositions"] = decompositions

        ql = q.lower()
        if "2nf" in ql or "second normal" in ql:
            d = decompositions["2NF"]
            answer.append("2NF decomposition suggested by the engine: " +
                          "; ".join("R(" + ", ".join(r) + ")" for r in d["relations"]) + ".")
            answer.extend("• " + step for step in d["steps"])
        if "3nf" in ql or "third normal" in ql or "transitive" in ql or "normaliz" in ql:
            d = decompositions["3NF"]
            answer.append("3NF synthesis suggested by the engine: " +
                          "; ".join("R(" + ", ".join(r) + ")" for r in d["relations"]) + ".")
            answer.extend("• " + step for step in d["steps"])
        for label, d in decompositions.items():
            answer.append(
                f"{label} checks: lossless join = {'yes' if d['lossless_by_chase'] else 'no'}; "
                f"dependency preserving = {'yes' if d['dependency_preserving'] else 'no'}."
            )
        if any(not item["holds_in_uploaded_rows"] for item in fd_evidence):
            answer.append(
                "Warning: at least one selected FD conflicts with the uploaded rows. "
                "Review the examples and confirm whether the rule is intended before normalizing."
            )
        answer.append(
            "Important: FDs are business rules. The uploaded rows can contradict a rule, "
            "but a finite sample cannot prove that a rule is universally true."
        )
        actions.append({"type": "review_dependencies", "label": "Review selected functional dependencies",
                        "validated": True, "requires_confirmation": True})
    elif columns:
        answer.append(
            "No functional dependencies are selected in the Rules step yet. "
            "I can profile the CSV, but I cannot reliably decide 2NF or 3NF without the business-rule FDs."
        )
        answer.append(
            "Go to Rules, select or add dependencies, then ask again. "
            "Data-pattern suggestions are evidence from this sample, not proof of business rules."
        )
        from backend.engine.data_tools import discover_fds
        observed = discover_fds(csv_rows, columns, max_lhs=2) if csv_rows else []
        findings["observed_sample_dependencies"] = observed[:20]
        if observed:
            answer.append("Potential dependencies observed in this sample (review before selecting): " +
                          "; ".join(
                              "{" + ", ".join(f["lhs"]) + "} → " + ", ".join(f["rhs"])
                              for f in observed[:10]
                          ) + ".")

    if rejected_fds:
        findings["rejected_dependencies"] = len(rejected_fds)
        answer.append(f"{len(rejected_fds)} malformed or unknown selected dependency/dependencies were ignored.")

    if not answer:
        answer.append(
            "Upload a CSV and select functional dependencies in Rules. I can then explain "
            "candidate keys, normal-form violations, decompositions and verification results."
        )

    grounded = "\n".join(answer)
    # Optional language generation only. It receives engine findings and cannot
    # change the analysis or execute DDL.
    try:
        from backend.ai.llm_client import get_client
        client = get_client()
        generated = client.complete(
            "You are AutoNormalizer's DBMS tutor. Explain only the supplied deterministic "
            "engine findings. Never invent FDs, keys, violations or decomposition results. "
            "Mention uncertainty when business rules are not confirmed. Do not claim to run SQL.",
            "Student question: " + q + "\nVerified engine findings:\n" + grounded
            + "\nStructured findings: " + json.dumps(findings, default=list)[:10000],
            max_tokens=1000,
        ).strip()
        if generated:
            return {
                "source": "llm", "answer": generated, "findings": findings,
                "actions": actions,
                "note": "Optional AI wording over deterministic findings. Normalization and verification run without AI; no DDL is executed."
            }
    except Exception:
        pass

    return {
        "source": "offline-guide", "answer": grounded, "findings": findings,
        "actions": actions,
        "note": "Offline, dataset-aware explanation from the deterministic engine. No API key required; no DDL or data-changing SQL is executed."
    }

