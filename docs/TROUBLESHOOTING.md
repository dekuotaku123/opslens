# Troubleshooting

| Symptom | Cause / fix |
|---|---|
| **Ollama unavailable** (`llm_unavailable`, red Ollama dot) | Start the Ollama app (tray) or the Windows service. Check `curl http://127.0.0.1:11434/api/version`. Don't start a second `ollama serve` if one is already running. |
| **Model missing** (`llm_model_missing`) | `ollama pull qwen3.5:4b`, then confirm with `ollama list`. The name must match `OLLAMA_MODEL` exactly. |
| **Model timeout** (`Ollama call exceeded 120s`) | The first call loads the model into VRAM (slow). Keep `OLLAMA_KEEP_ALIVE=10m`, close other GPU-heavy apps, and keep `OLLAMA_NUM_CTX=8192`. On CPU-only machines raise `OLLAMA_TIMEOUT_SECONDS`. Check `ollama ps` to confirm GPU offload. |
| **Malformed model output** (`no schema-valid output after N attempts`) | Raise `LLM_RETRIES` (max 5) or try `OLLAMA_THINK=true` (slower, often more reliable with Qwen 3.5). Ollama may ignore `format` when thinking is off (ollama#14645). OpsLens validates locally anyway. |
| **Docker failure** | Make sure Docker Desktop is running with the WSL2 backend. `docker compose config` validates the file, and `docker compose ps` / `docker compose logs <svc>` show state. Images are pulled from Docker Hub on the first `up`. |
| **PostgreSQL failure** | `docker compose logs postgres`. The init script runs **only on an empty volume**: if you changed passwords after the first start, either change them back or `scripts\stop.ps1 -ResetData`. Errors such as `password authentication failed for user "opslens_app"` mean `.env` and the volume disagree. |
| `relation "incidents" does not exist` | Run `alembic upgrade head` from `backend` with the venv active. |
| **Redis failure** | `docker compose logs redis` and `docker exec opslens-redis-1 redis-cli ping`. The worker logs `redis_error` and retries every 2 s. |
| **Prometheus failure** (`prometheus_unavailable`) | Check http://127.0.0.1:9090/targets: all 4 jobs should be UP. If services show DOWN, check `docker compose ps` and the service logs. |
| **Loki failure / logs missing** | `curl http://127.0.0.1:3100/ready`, then `docker compose logs otel-collector` for `otlphttp/loki` errors. Logs reach Loki only via OTLP, not Docker stdout. If severity filtering returns nothing, set `LOKI_SEVERITY_LABEL=detected_level`. |
| **Tempo failure / no traces** | `curl http://127.0.0.1:3200/ready` and the collector logs. The tempo container runs as root to write its named volume (documented in compose). |
| **Frontend connection failure** ("Cannot reach the OpsLens backend") | Start the backend on `127.0.0.1:8000`, or set `OPSLENS_API_URL` for Vite. The dev server proxies `/api`; CORS is only needed when the frontend is served elsewhere (`CORS_ORIGINS`). |
| **Port conflicts** | `scripts\check_environment.ps1` lists listeners. Common culprits: a local PostgreSQL (5432) or Redis (6379) service. Stop it, or change the published port in `docker-compose.yml` and the matching URL in `.env`. |
| Scenario buttons disabled / 403 | Set `FAULT_INJECTION_ENABLED=true`, `ENVIRONMENT=development` and a `FAULT_ADMIN_TOKEN` of 8+ chars, then recreate the services (`docker compose up -d`) and restart the backend. |
| `fault_api_unavailable` (502) | The backend has fault injection on but the services don't; they read the same `.env` through compose, so run `docker compose up -d` again. |
| Investigation stuck "running" after a crash | On restart the backend marks it failed ("interrupted by backend restart"). Re-run it. |
| `investigation_in_progress` (409) | An investigation for this incident is already pending or running. Wait, or open its workspace. |
| PowerShell blocks scripts | Run with `powershell -ExecutionPolicy Bypass -File scripts\<name>.ps1`. |
| High memory on 16 GB | Containers are memory-limited (about 3.8 GB in total) and only one model is loaded. Close Grafana (`--profile grafana`) if unused. Watch `docker stats` and `ollama ps` during demos. |
