FROM python:3.12-slim
WORKDIR /app
COPY web.py /app/web.py
CMD ["python", "-u", "/app/web.py", "--db", "/config/analyse-inventar.sqlite", "--port", "8099", "--ingress"]
