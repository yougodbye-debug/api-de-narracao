"""Worker da API de narração — roda na máquina com o TTS, NÃO no Render.

Loop infinito:
  1. Busca pedidos pendentes em GET /v1/fila (header X-Worker-Key).
  2. Marca o pedido como "processando".
  3. Gera o áudio com o comando local de TTS:
       /opt/hatch/bin/tts speak --language <idioma> --voice <voz>
           --speed <velocidade> --format <formato>
           --output <arquivo> --text-stdin
     O texto vai pela entrada padrão (stdin), nunca na linha de comando.
  4. Mede a duração com ffprobe (se disponível).
  5. Envia o arquivo de volta com POST multipart /v1/pedidos/{id}/resultado.
     Se a geração falhar, envia {"erro": "..."} em JSON.

Um pedido por vez. Pausa de 120 segundos entre as verificações da fila.

Variáveis de ambiente:
  API_BASE_URL  ex.: https://api-de-narracao.onrender.com (sem barra no fim)
  WORKER_KEY    mesma chave configurada no Render (X-Worker-Key)

Uso:
  API_BASE_URL=https://sua-api.onrender.com WORKER_KEY=chave-secreta python3 worker.py
"""

import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

API_BASE_URL = os.environ.get("API_BASE_URL", "").rstrip("/")
WORKER_KEY = os.environ.get("WORKER_KEY", "")
POLL_INTERVAL = 120  # segundos entre as verificações da fila
TTS_CMD = "/opt/hatch/bin/tts"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [worker] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


def api_request(method, path, headers=None, data=None, files=None):
    """Chamada HTTP simples. `files` = (nome_do_campo, nome_arquivo, bytes)."""
    url = f"{API_BASE_URL}{path}"
    hdrs = {"X-Worker-Key": WORKER_KEY}
    if headers:
        hdrs.update(headers)

    body = data
    if files is not None:
        # Multipart montado na mão (sem dependências externas).
        boundary = "----narracao-worker-" + str(int(time.time() * 1000))
        hdrs["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        parts = b""
        for name, value in (data or {}).items():
            parts += (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode()
        field, filename, content = files
        parts += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
        body = parts
    elif data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode()
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return e.code, {"detail": raw}
    except Exception as e:  # rede fora, API dormindo, etc.
        return None, {"detail": str(e)}


def medir_duracao(path):
    """Duração em segundos via ffprobe; None se não disponível."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", path],
            capture_output=True, text=True, timeout=30,
        )
        return float(out.stdout.strip())
    except Exception:
        return None


def gerar_audio(job):
    """Gera o MP3 com o TTS local. Devolve (caminho, duracao) ou levanta erro."""
    tmp = tempfile.NamedTemporaryFile(
        suffix=f".{job['formato']}", delete=False
    )
    tmp.close()
    cmd = [
        TTS_CMD, "speak",
        "--language", job["idioma"],
        "--voice", job["voz"],
        "--speed", str(job["velocidade"]),
        "--format", job["formato"],
        "--output", tmp.name,
        "--text-stdin",
    ]
    log.info("gerando áudio do pedido %s (voz=%s, idioma=%s, velocidade=%s)",
             job["job_id"], job["voz"], job["idioma"], job["velocidade"])
    proc = subprocess.run(
        cmd, input=job["texto"], capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "erro desconhecido").strip()
        raise RuntimeError(f"TTS falhou (código {proc.returncode}): {err}")
    duracao = medir_duracao(tmp.name)
    log.info("áudio gerado: %s, duração %.1fs", tmp.name, duracao or -1)
    return tmp.name, duracao


def processar(job):
    job_id = job["job_id"]
    status, _ = api_request("POST", f"/v1/pedidos/{job_id}/processando")
    if status != 200:
        log.warning("não consegui marcar %s como processando (HTTP %s)", job_id, status)
        return
    try:
        caminho, duracao = gerar_audio(job)
    except Exception as e:
        log.error("falha ao gerar áudio de %s: %s", job_id, e)
        api_request("POST", f"/v1/pedidos/{job_id}/resultado",
                    data={"erro": str(e)})
        return
    try:
        with open(caminho, "rb") as f:
            audio_bytes = f.read()
        form = {}
        if duracao is not None:
            form["duracao_segundos"] = str(duracao)
        status, _ = api_request(
            "POST", f"/v1/pedidos/{job_id}/resultado",
            data=form,
            files=("audio", f"narracao-{job_id}.{job['formato']}", audio_bytes),
        )
        if status == 200:
            log.info("pedido %s pronto e enviado", job_id)
        else:
            log.error("falha ao enviar resultado de %s (HTTP %s)", job_id, status)
    finally:
        try:
            os.unlink(caminho)
        except OSError:
            pass


def main():
    if not API_BASE_URL:
        print("Defina API_BASE_URL (ex.: https://sua-api.onrender.com)", file=sys.stderr)
        sys.exit(1)
    if not WORKER_KEY:
        print("Defina WORKER_KEY", file=sys.stderr)
        sys.exit(1)
    log.info("worker iniciado, API em %s, verificando a fila a cada %ss",
             API_BASE_URL, POLL_INTERVAL)
    while True:
        try:
            status, jobs = api_request("GET", "/v1/fila")
            if status is None:
                log.warning("não consegui falar com a API: %s", jobs.get("detail"))
            elif status != 200:
                log.warning("fila retornou HTTP %s: %s", status, jobs)
            elif jobs:
                log.info("%d pedido(s) pendente(s)", len(jobs))
                processar(jobs[0])  # um por vez
            else:
                log.info("fila vazia")
        except Exception as e:
            log.exception("erro no loop: %s", e)
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
