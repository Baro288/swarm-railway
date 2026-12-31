FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir mcp==1.29.0 uvicorn==0.52.1 starlette==1.6.0
COPY swarm.py server.py ./
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 SWARM_BIND=0.0.0.0
CMD ["python", "server.py"]
