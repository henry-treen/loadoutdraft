FROM python:3.12-slim

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

ENV LOADOUTDRAFT_DB=/srv/catalog.db

EXPOSE 8080

# Shell form so ${PORT} expands: Render (and most PaaS hosts) inject PORT at
# runtime; Fly/local runs fall back to 8080.
#
# --proxy-headers + --forwarded-allow-ips="*" make the app honour
# X-Forwarded-Proto. Without it every generated absolute URL (og:image, og:url)
# comes out as http:// on an https:// page, and chat clients drop the preview
# image as mixed content. The container is only reachable through the platform
# proxy, so trusting those headers here is safe.
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --http h11 --ws websockets \
    --proxy-headers --forwarded-allow-ips="*"
