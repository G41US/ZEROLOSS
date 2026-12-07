FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
RUN useradd -m -u 1000 user
USER user
WORKDIR /home/user
RUN git clone --depth 1 https://github.com/G41US/ZEROLOSS app && pip install --user --no-cache-dir websockets
WORKDIR /home/user/app
EXPOSE 7860
CMD ["python", "-u", "-m", "zeroloss.scanner"]
