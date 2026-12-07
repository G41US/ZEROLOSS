FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir "websockets>=13"
COPY . .
CMD ["python", "-u", "-m", "zeroloss.scanner"]
