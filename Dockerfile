# LabSlot: Python standard library only, no pip install needed
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8000 \
    LABBOOK_DB=/data/labbook.db \
    TZ=Asia/Kolkata
COPY labbook ./labbook
COPY web ./web
COPY run.py ./
# Runs as root because Railway and Render mount their storage volume owned by root
RUN mkdir -p /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/health',timeout=4)"
CMD ["python", "run.py"]
