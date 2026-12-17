# One container for 12-KOUL: the built React site + the FastAPI server, same address.

# 1) Build the frontend. VITE_API_BASE_URL=/ makes the site call the API on its own address.
FROM node:22-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# The site imports the menu straight from the backend data folder.
COPY backend/app/data/menu.json /app/backend/app/data/menu.json
RUN VITE_API_BASE_URL=/ npx vite build

# 2) Python server that also serves the built site.
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FRONTEND_DIST=/app/frontend/dist
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend/ backend/
COPY --from=frontend /app/frontend/dist /app/frontend/dist
# One worker: conversations are kept in memory.
CMD ["sh", "-c", "uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
