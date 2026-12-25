FROM python:3.12-slim

WORKDIR /app

# TZ=Pacific/Auckland is set in docker-compose. Slim images ship without
# zoneinfo, so libc (and therefore "today") stayed on UTC and Friday evening
# in Auckland was still "today" until 13:00 NZDT.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY main.py gdrive.py plex_poller.py home_assistant_poller.py cf_access.py ./
COPY static/ ./static/

EXPOSE 8000

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
