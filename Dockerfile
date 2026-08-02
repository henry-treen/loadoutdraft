FROM python:3.12-slim

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

ENV LOADOUTDRAFT_DB=/srv/catalog.db

EXPOSE 8080

# Shell form so ${PORT} expands: Render (and most PaaS hosts) inject PORT at
# runtime; Fly/local runs fall back to 8080.
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --http h11 --ws websockets
