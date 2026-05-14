FROM nvidia/cuda:12.8.1-cudnn-runtime-ubuntu24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
        git \
        python3 \
        python3-dev \
        python3-pip \
        python3-venv \
    && python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip setuptools wheel \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY aistar_ai ./aistar_ai
COPY dashboard_ui ./dashboard_ui
COPY dashboard.py llm_server.py README.md ./

RUN mkdir -p /app/logs /app/runtime /app/models

EXPOSE 8765

CMD ["python", "dashboard.py", "--host", "0.0.0.0", "--port", "8765", "--worker-host", "127.0.0.1", "--worker-port", "8101"]
