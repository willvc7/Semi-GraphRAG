FROM python:3.11-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

# 虛擬環境放在 /opt/venv：docker-compose 會把專案目錄 bind-mount 到 /app，
# 放在 /app/.venv 會被主機的目錄蓋掉。
ENV PYTHONPATH=/app \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH"

# 依 uv.lock 安裝鎖定版本（--frozen：lock 與 pyproject 不一致時直接失敗，而非重新解析）
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .

EXPOSE 8888

CMD ["python", "-m", "src.api.main"]
