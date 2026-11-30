# syntax=docker/dockerfile:1.7
# Backend image: flagship API + the 30 sibling projects it integrates.
# Build context = Trading-UK checkout; the flagship arrives as the named context `flagship`.
# Base images are pinned by tag; pin by digest before publishing an image anywhere.
ARG PYTHON_IMAGE=python:3.12.8-slim-bookworm
ARG NODE_IMAGE=node:20.18.1-bookworm-slim
ARG RUST_IMAGE=rust:1.83.0-slim-bookworm

FROM ${RUST_IMAGE} AS rust-build
WORKDIR /src
COPY european-cross-exchange-arbitrage-simulator ./european-cross-exchange-arbitrage-simulator
COPY multi-asset-smart-order-router ./multi-asset-smart-order-router
RUN cd european-cross-exchange-arbitrage-simulator && cargo build --release --locked \
 && cd ../multi-asset-smart-order-router && cargo build --release --locked

FROM ${NODE_IMAGE} AS node-build
WORKDIR /src
COPY trading-212-mcp-server ./trading-212-mcp-server
COPY ig-mcp-server ./ig-mcp-server
COPY saxo-mcp-server ./saxo-mcp-server
COPY oanda-mcp-server ./oanda-mcp-server
RUN set -eu; for d in trading-212-mcp-server ig-mcp-server saxo-mcp-server oanda-mcp-server; do \
      (cd "$d" && npm ci --no-audit --no-fund && npm run build && npm prune --omit=dev); \
    done

FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    UKT_MODE=OFFLINE_SIMULATION TRADING_UK_ROOT=/opt/trading-uk
COPY --from=node-build /usr/local/bin/node /usr/local/bin/node
WORKDIR /opt/trading-uk
COPY . .
COPY --from=rust-build /src/european-cross-exchange-arbitrage-simulator/target/release/eu-arb-sim \
     ./european-cross-exchange-arbitrage-simulator/target/release/eu-arb-sim
COPY --from=rust-build /src/multi-asset-smart-order-router/target/release/masor-cli \
     ./multi-asset-smart-order-router/target/release/masor-cli
COPY --from=node-build /src/trading-212-mcp-server ./trading-212-mcp-server
COPY --from=node-build /src/ig-mcp-server ./ig-mcp-server
COPY --from=node-build /src/saxo-mcp-server ./saxo-mcp-server
COPY --from=node-build /src/oanda-mcp-server ./oanda-mcp-server
COPY --from=flagship . ./uk-agentic-institutional-trading-platform
WORKDIR /opt/trading-uk/uk-agentic-institutional-trading-platform
RUN python -m pip install --upgrade pip setuptools wheel \
 && python -m pip install -r backend/requirements.lock \
 && python -m pip install --no-deps --no-build-isolation -e backend \
 && python scripts/install_siblings.py /opt/trading-uk \
 && useradd --system --uid 10001 --home-dir /nonexistent ukt
USER 10001
EXPOSE 8031
CMD ["python", "-m", "uvicorn", "uk_trading.api.main:app", "--host", "0.0.0.0", "--port", "8031"]
