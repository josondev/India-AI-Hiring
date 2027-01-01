FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libatomic1 \
        libcap2 \
        libgssapi-krb5-2 \
        libicu72 \
        libltdl7 \
        libssl3 \
        libunwind8 \
        unixodbc \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir -r requirements.txt

COPY address_parser.py api.py chat_security.py credential_protection.py demo.py \
     integrations.py llm_phraser.py ndr_poller.py outbox.py pii_guard.py rate_limiter.py \
     reminder_worker.py schema.py tms_client.py web_pages.py workflow.py ./

RUN useradd --create-home --uid 10001 appuser
USER 10001

EXPOSE 8000

CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
