FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir Pillow pillow-heif
COPY web.py review_store.py previews.py copy_plan.py places.py /app/
COPY static/ /app/static/
CMD ["python", "-u", "/app/web.py", "--db", "/config/analyse-inventar.sqlite", "--decisions", "/data/review-decisions.sqlite", "--media-root", "/media/YDRIVE/bilder", "--port", "8099", "--ingress"]
