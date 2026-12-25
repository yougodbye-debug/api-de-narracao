"""API de narração — v1.

Backend pequeno (FastAPI + SQLite) que funciona como fila de pedidos de
narração. Ele NÃO gera áudio: guarda os pedidos, e um worker separado
(worker.py, que roda na máquina com o TTS) busca os pendentes, gera o MP3
e devolve o arquivo aqui.

Endpoints de cliente (header X-API-Key):
  GET  /                        health check
  POST /v1/narrar              cria um pedido
  GET  /v1/pedidos             lista pedidos recentes
  GET  /v1/pedidos/{id}       status de um pedido
  GET  /v1/pedidos/{id}/audio baixa o MP3 pronto
  GET  /v1/contador            áudios prontos na semana

Endpoints do worker (header X-Worker-Key):
  GET  /v1/fila                       pedidos pendentes
  POST /v1/pedidos/{id}/processando   marca como processando
  POST /v1/pedidos/{id}/resultado    envia o áudio ou marca erro
"""

import os
import sqlite3
import uuid
from datetime import date, timedelta
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
AUDIO_DIR = DATA_DIR / "audio"
DB_PATH = DATA_DIR / "jobs.db"

API_KEY = os.environ.get("API_KEY", "")
WORKER_KEY = os.environ.get("WORKER_KEY", "")

app = FastAPI(title="API de narração", version="1.0.0")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    with get_db() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                texto TEXT NOT NULL,
                voz TEXT NOT NULL,
                idioma TEXT NOT NULL,
                formato TEXT NOT NULL,
                velocidade INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pendente',
                erro TEXT,
                duracao_segundos REAL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )"""
        )


@app.on_event("startup")
def on_startup():
    init_db()


def require_api_key(x_api_key: str | None = Header(default=None)):
    if not API_KEY or x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="X-API-Key inválida ou ausente")


def require_worker_key(x_worker_key: str | None = Header(default=None)):
    if not WORKER_KEY or x_worker_key != WORKER_KEY:
        raise HTTPException(status_code=401, detail="X-Worker-Key inválida ou ausente")


def job_to_dict(row):
    return {
        "job_id": row["id"],
        "status": row["status"],
        "texto": row["texto"],
        "voz": row["voz"],
        "idioma": row["idioma"],
        "formato": row["formato"],
        "velocidade": row["velocidade"],
        "erro": row["erro"],
        "duracao_segundos": row["duracao_segundos"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


class NarrarRequest(BaseModel):
    texto: str
    voz: str = "default"
    idioma: str = "pt_BR"
    formato: str = "mp3"
    velocidade: int = 100


@app.get("/")
def health():
    return {"ok": True}


@app.post("/v1/narrar", status_code=201)
def narrar(body: NarrarRequest, _key: str | None = Header(default=None, alias="X-API-Key")):
    require_api_key(_key)
    if not body.texto or not body.texto.strip():
        raise HTTPException(status_code=422, detail="texto é obrigatório")
    if body.formato not in ("mp3", "wav"):
        raise HTTPException(status_code=422, detail="formato deve ser mp3 ou wav")
    if not 1 <= body.velocidade <= 200:
        raise HTTPException(status_code=422, detail="velocidade deve ser de 1 a 200")
    job_id = uuid.uuid4().hex[:12]
    init_db()
    with get_db() as conn:
        conn.execute(
            "INSERT INTO jobs (id, texto, voz, idioma, formato, velocidade)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (job_id, body.texto, body.voz, body.idioma, body.formato, body.velocidade),
        )
    return {"job_id": job_id, "status": "pendente"}


@app.get("/v1/pedidos")
def listar_pedidos(_key: str | None = Header(default=None, alias="X-API-Key")):
    require_api_key(_key)
    init_db()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, status, created_at FROM jobs ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
    return [
        {"job_id": r["id"], "status": r["status"], "created_at": r["created_at"]}
        for r in rows
    ]


@app.get("/v1/pedidos/{job_id}")
def consultar_pedido(job_id: str, _key: str | None = Header(default=None, alias="X-API-Key")):
    require_api_key(_key)
    init_db()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="pedido não encontrado")
    out = {
        "job_id": row["id"],
        "status": row["status"],
        "created_at": row["created_at"],
    }
    if row["status"] == "pronto":
        out["download_url"] = f"/v1/pedidos/{job_id}/audio"
        out["duracao_segundos"] = row["duracao_segundos"]
    if row["status"] == "erro":
        out["erro"] = row["erro"]
    return out


@app.get("/v1/pedidos/{job_id}/audio")
def baixar_audio(job_id: str, _key: str | None = Header(default=None, alias="X-API-Key")):
    require_api_key(_key)
    init_db()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="pedido não encontrado")
    if row["status"] != "pronto":
        raise HTTPException(status_code=409, detail=f"áudio ainda não está pronto (status: {row['status']})")
    path = AUDIO_DIR / f"{job_id}.{row['formato']}"
    if not path.exists():
        raise HTTPException(status_code=404, detail="arquivo de áudio não encontrado no servidor")
    return FileResponse(
        path,
        media_type="audio/mpeg" if row["formato"] == "mp3" else "audio/wav",
        filename=f"narracao-{job_id}.{row['formato']}",
    )


@app.get("/v1/contador")
def contador(_key: str | None = Header(default=None, alias="X-API-Key")):
    require_api_key(_key)
    init_db()
    hoje = date.today()
    segunda = hoje - timedelta(days=hoje.weekday())
    with get_db() as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status = 'pronto'"
            " AND date(created_at) >= ?",
            (segunda.isoformat(),),
        ).fetchone()[0]
    return {"audios_gerados_semana": n, "semana_inicio": segunda.isoformat()}


@app.get("/v1/fila")
def fila(_key: str | None = Header(default=None, alias="X-Worker-Key")):
    require_worker_key(_key)
    init_db()
    with get_db() as conn:
        # Reaproveita pedidos travados em "processando" há mais de 15 min
        # (ex.: o worker morreu no meio da geração). Sem isso, o pedido
        # ficaria preso para sempre, pois a fila só devolve "pendente".
        conn.execute(
            "UPDATE jobs SET status = 'pendente', updated_at = datetime('now')"
            " WHERE status = 'processando'"
            " AND updated_at < datetime('now', '-15 minutes')"
        )
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status = 'pendente'"
            " ORDER BY created_at ASC LIMIT 10"
        ).fetchall()
    return [job_to_dict(r) for r in rows]


@app.post("/v1/pedidos/{job_id}/processando")
def marcar_processando(job_id: str, _key: str | None = Header(default=None, alias="X-Worker-Key")):
    require_worker_key(_key)
    init_db()
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE jobs SET status = 'processando', updated_at = datetime('now')"
            " WHERE id = ? AND status = 'pendente'",
            (job_id,),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="pedido não encontrado ou não está pendente")
    return {"job_id": job_id, "status": "processando"}


@app.post("/v1/pedidos/{job_id}/resultado")
async def enviar_resultado(
    job_id: str,
    request: Request,
    _key: str | None = Header(default=None, alias="X-Worker-Key"),
):
    """Recebe o áudio pronto (multipart, campo 'audio') ou um erro.

    - Multipart: campo 'audio' com o arquivo, campo opcional
      'duracao_segundos'.
    - JSON: {"erro": "..."} marca o pedido como erro, sem arquivo.
    """
    require_worker_key(_key)
    init_db()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="pedido não encontrado")

    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            data = await request.json()
        except Exception:
            raise HTTPException(status_code=422, detail="JSON inválido")
        erro = data.get("erro") if isinstance(data, dict) else None
        if not erro:
            raise HTTPException(status_code=422, detail="JSON deve ter o campo 'erro'")
        with get_db() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'erro', erro = ?, updated_at = datetime('now')"
                " WHERE id = ?",
                (erro, job_id),
            )
        return {"job_id": job_id, "status": "erro"}

    # Multipart com o arquivo.
    form = await request.form()
    audio = form.get("audio")
    duracao_raw = form.get("duracao_segundos")
    duracao = None
    if duracao_raw not in (None, ""):
        try:
            duracao = float(duracao_raw)
        except ValueError:
            raise HTTPException(status_code=422, detail="duracao_segundos deve ser número")
    if audio is None or not hasattr(audio, "read"):
        raise HTTPException(
            status_code=422,
            detail="envie o arquivo no campo 'audio' (multipart) ou um JSON {erro: ...}",
        )
    path = AUDIO_DIR / f"{job_id}.{row['formato']}"
    path.write_bytes(await audio.read())
    with get_db() as conn:
        conn.execute(
            "UPDATE jobs SET status = 'pronto', duracao_segundos = ?, erro = NULL,"
            " updated_at = datetime('now') WHERE id = ?",
            (duracao, job_id),
        )
    return {"job_id": job_id, "status": "pronto", "duracao_segundos": duracao}
