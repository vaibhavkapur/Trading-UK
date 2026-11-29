FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml README.md plan.md ./
COPY src ./src
COPY configs ./configs
COPY fixtures ./fixtures
COPY scripts ./scripts
COPY docs ./docs

ENV PYTHONPATH=/app/src
ENV PYTHONUNBUFFERED=1

EXPOSE 8080

CMD ["python3", "scripts/run_demo.py"]
