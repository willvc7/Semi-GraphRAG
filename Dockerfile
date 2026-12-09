FROM python:3.11-slim

# 固定 uv 版本（與本機開發一致），避免 latest 隨時變動導致建置不可重現
COPY --from=ghcr.io/astral-sh/uv:0.11.15 /uv /uvx /bin/

WORKDIR /app

# 虛擬環境放在 /opt/venv：docker-compose 會把專案目錄 bind-mount 到 /app，
# 放在 /app/.venv 會被主機的目錄蓋掉。
ENV PYTHONPATH=/app \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/opt/venv/bin:$PATH"

# 選用：企業 TLS 檢查（如 Zscaler）的根憑證放在 docker/certs/*.crt（見該資料夾 README）。
# 加入系統信任清單後，以 SSL_CERT_FILE / REQUESTS_CA_BUNDLE 讓 uv、httpx、requests 都改用系統清單
# （它們預設使用各自內建的 CA，不認系統新增的憑證）。資料夾為空時不影響任何行為。
COPY docker/certs/ /usr/local/share/ca-certificates/extra/
RUN update-ca-certificates
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt

# 依 uv.lock 安裝鎖定版本（--frozen：lock 與 pyproject 不一致時直接失敗，而非重新解析）
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .

EXPOSE 8888

CMD ["python", "-m", "src.api.main"]
