FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY configs ./configs
COPY fixtures ./fixtures
COPY src ./src
COPY scripts ./scripts

RUN pip install --no-cache-dir -e ".[api,http,postgres]"

ENV PYTHONPATH=/app/src
ENV SAXO_MODE=local_mock
ENV SAXO_ENVIRONMENT=SIM

EXPOSE 8000

CMD ["python", "-m", "saxo_engine.cli", "demo", "--config", "configs/sim_config.json", "--output-dir", "artifacts/demo"]
