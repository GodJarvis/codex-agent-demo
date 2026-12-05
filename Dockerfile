FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    CODEX_HOME=/data/codex AGENT_WORKSPACE=/data/workspace
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --create-home --uid 10001 agent \
    && mkdir -p /data/codex /data/workspace \
    && chown -R agent:agent /data
COPY agent ./agent
USER agent
EXPOSE 8000
CMD ["uvicorn", "agent.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
