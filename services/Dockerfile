FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY pyproject.toml requirements.lock ./
RUN pip install -r requirements.lock
COPY opslens_services ./opslens_services
RUN pip install --no-deps . && useradd --uid 10001 --no-create-home appuser
USER appuser

# The concrete service is selected by the compose "command".
CMD ["uvicorn", "opslens_services.user_service.app:app", "--host", "0.0.0.0", "--port", "8101"]
