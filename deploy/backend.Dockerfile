# MDM Copilot backend (FastAPI). Build from the repo root:
#   docker build -f deploy/backend.Dockerfile -t mdm-backend .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /srv

# Same layout as the repo: config.py finds data/ two levels above backend/app.
# Dependencies first (cached layer); the code runs from backend/ with `python -m`, so it is not installed.
COPY backend/pyproject.toml backend/pyproject.toml
RUN pip install ./backend && pip uninstall -y mdm-copilot-backend
COPY backend/app backend/app
COPY backend/db backend/db

COPY data data
COPY deploy/backend-start.sh /usr/local/bin/backend-start.sh
RUN sed -i 's/\r$//' /usr/local/bin/backend-start.sh && chmod +x /usr/local/bin/backend-start.sh

WORKDIR /srv/backend
EXPOSE 8200
CMD ["backend-start.sh"]
