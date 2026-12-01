# Hugging Face Spaces (Docker) — cổng bắt buộc 7860
FROM mcr.microsoft.com/playwright/python:v1.48.0-jammy

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PORT=7860 \
    HEADLESS=true \
    HOME=/home/user

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py save_session.py ./

# HF Spaces chạy container bằng user UID 1000 → tạo user khớp và cấp quyền
RUN useradd -m -u 1000 user \
    && chown -R user:user /app \
    && chmod -R 755 /ms-playwright \
    && chmod -R 777 /home/user

USER user

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:7860/health', timeout=4)"

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "7860", "--workers", "1"]
