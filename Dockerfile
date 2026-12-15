# Stage 1: Build Nuxt 3 Frontend
FROM node:26-slim AS frontend-builder
WORKDIR /app/frontend

COPY frontend/package*.json ./
RUN npm ci

COPY frontend/ ./
RUN npm run generate

# Stage 2: Production Backend Runtime
FROM python:3.11-slim AS runtime

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python requirements and Ravel's checks (packages/ravel-check, the ravel-security package, which carries the
# guard model and its hashes)
COPY backend/requirements.txt ./backend/
COPY packages/ravel-check ./packages/ravel-check
RUN pip install --no-cache-dir -r backend/requirements.txt ./packages/ravel-check

# Copy backend application source
COPY backend/ ./backend/

# Copy compiled frontend from Stage 1
COPY --from=frontend-builder /app/frontend/.output/public ./frontend/.output/public

# Create non-root user and persistent directories
RUN useradd -m -u 1000 ravel && \
    mkdir -p /app/backend/data && \
    chown -R ravel:ravel /app

USER ravel

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -f http://localhost:8000/api/health || exit 1

WORKDIR /app/backend
# A connection that has not sent a request's headers within 10 seconds is closed (server_protocol.py), and one idle
# after an answer within 5
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--http", "server_protocol:Protocol", "--timeout-keep-alive", "5"]