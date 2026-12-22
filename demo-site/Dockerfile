# AgentPilot demo site: deterministic target for the agent (spec 9.11).
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /site
RUN pip install "fastapi>=0.115,<1.0" "uvicorn>=0.30" "jinja2>=3.1" "python-multipart>=0.0.9" "itsdangerous>=2.2"
COPY . /site
RUN useradd --uid 10002 demo
USER demo
EXPOSE 8080
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
