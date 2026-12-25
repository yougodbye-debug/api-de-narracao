# API de narração — v1

API pequena que recebe pedidos de narração, guarda numa fila e devolve o MP3
pronto. Ela **não gera o áudio**: quem gera é o `worker.py`, que roda na
máquina onde está o TTS e busca os pedidos pendentes de tempos em tempos.

## Como funciona

1. Seu sistema (ou o Claude Code) manda `POST /v1/narrar` com o texto.
2. A API devolve um `job_id` com status `pendente`.
3. O worker busca a fila a cada 2 minutos, gera o áudio e envia de volta.
4. Você consulta `GET /v1/pedidos/{job_id}` até o status virar `pronto` e
   baixa o áudio em `GET /v1/pedidos/{job_id}/audio`.

## Deploy no Render (plano gratuito)

1. Suba esta pasta para um repositório no GitHub (ou GitLab/Bitbucket).
2. No painel do Render: **New → Web Service** → conecte o repositório.
   O arquivo `render.yaml` já descreve o serviço (Blueprint), então o Render
   preenche nome, plano gratuito e os comandos de build e start sozinho.
   Se preferir criar manualmente: Runtime **Python**, Build Command
   `pip install -r requirements.txt`, Start Command
   `uvicorn main:app --host 0.0.0.0 --port $PORT`.
3. Em **Environment**, crie duas variáveis (valores secretos, diferentes):
   - `API_KEY` — chave que seu sistema usa no header `X-API-Key`.
   - `WORKER_KEY` — chave que o worker usa no header `X-Worker-Key`.
   Sem elas, todos os endpoints devolvem 401.
4. Aguarde o deploy e anote a URL, ex.:
   `https://api-de-narracao.onrender.com`.

## Rodar o worker (na máquina com o TTS)

```bash
export API_BASE_URL=https://api-de-narracao.onrender.com
export WORKER_KEY=sua-chave-do-worker
python3 worker.py
```

Deixe rodando em segundo plano (ou como serviço). Ele verifica a fila a cada
2 minutos e processa um pedido por vez.

## Exemplos com curl

```bash
API=https://api-de-narracao.onrender.com
KEY=sua-chave-da-api

# Criar um pedido
curl -s -X POST $API/v1/narrar \
  -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"texto": "Todo ano você promete mudar. E todo janeiro faz igual?",
       "voz": "default", "idioma": "pt_BR", "formato": "mp3", "velocidade": 100}'
# → {"job_id": "a1b2c3d4e5f6", "status": "pendente"}

# Consultar o status (repita até virar "pronto")
curl -s $API/v1/pedidos/a1b2c3d4e5f6 -H "X-API-Key: $KEY"
# → {"job_id": "...", "status": "pronto",
#    "download_url": "/v1/pedidos/a1b2c3d4e5f6/audio", "duracao_segundos": 67.0}

# Baixar o áudio
curl -s -o narracao.mp3 $API/v1/pedidos/a1b2c3d4e5f6/audio -H "X-API-Key: $KEY"

# Listar pedidos recentes
curl -s $API/v1/pedidos -H "X-API-Key: $KEY"

# Quantos áudios ficaram prontos nesta semana (segunda a domingo)
curl -s $API/v1/contador -H "X-API-Key: $KEY"
# → {"audios_gerados_semana": 3, "semana_inicio": "2026-12-21"}
```

## Endpoints

| Método | Rota | Auth | O que faz |
|--------|------|------|-----------|
| GET | `/` | — | Health check `{"ok": true}` |
| POST | `/v1/narrar` | `X-API-Key` | Cria um pedido |
| GET | `/v1/pedidos` | `X-API-Key` | Lista os 50 pedidos recentes |
| GET | `/v1/pedidos/{id}` | `X-API-Key` | Status + link de download quando pronto |
| GET | `/v1/pedidos/{id}/audio` | `X-API-Key` | Baixa o MP3 |
| GET | `/v1/contador` | `X-API-Key` | Áudios prontos na semana |
| GET | `/v1/fila` | `X-Worker-Key` | Pedidos pendentes (máx. 10) |
| POST | `/v1/pedidos/{id}/processando` | `X-Worker-Key` | Marca como processando |
| POST | `/v1/pedidos/{id}/resultado` | `X-Worker-Key` | Envia o áudio (multipart) ou `{"erro": "..."}` |

Campos de `/v1/narrar`: `texto` (obrigatório), `voz` (padrão `"default"`),
`idioma` (padrão `"pt_BR"`), `formato` (`"mp3"` ou `"wav"`, padrão `"mp3"`),
`velocidade` (1 a 200, padrão `100`).

## Limitações honestas da v1

- **O plano gratuito do Render dorme após inatividade.** A primeira chamada
  depois de um tempo parado pode demorar ~1 minuto (cold start). Chamadas
  seguintes são rápidas.
- **Os arquivos vivem no disco efêmero do Render.** Se o serviço reiniciar,
  os áudios salvos podem sumir (os pedidos continuam no banco, mas o arquivo
  some). Baixe o áudio assim que ficar pronto. Na v2 dá pra guardar os MP3
  num armazenamento de objetos (ex.: Cloudflare R2 ou S3).
- **Os pedidos levam alguns minutos.** O worker verifica a fila a cada
  2 minutos e gera um áudio por vez. Um áudio de ~1:40 costuma ficar pronto
  em 2 a 5 minutos depois do pedido.
- **As chaves são simples.** `API_KEY` e `WORKER_KEY` são segredos
  compartilhados nos headers. Não exponha a `WORKER_KEY` no seu sistema:
  só o worker precisa dela.
