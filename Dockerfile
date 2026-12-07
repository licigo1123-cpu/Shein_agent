# Reference container: entry /app/run.sh <build|infer|annotate|iterate|evaluate|serve> ...
FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY . /app
# warm the OCR model files into the image so runs need no network
RUN python -c "from rapidocr import RapidOCR; RapidOCR()" \
    && useradd -m -u 10001 auditor && mkdir -p /app/var /outputs && chown -R auditor /app/var /outputs
ENV AUDIT_PYTHON=python AUDIT_CACHE_DIR=/tmp/audit_cache PYTHONDONTWRITEBYTECODE=1
USER auditor
EXPOSE 8765
ENTRYPOINT ["/app/run.sh"]
CMD ["--help"]
