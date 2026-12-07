# آدرس رجیستری داکر (میرور Docker Hub)؛ از docker-compose.yml و .env مقدار می‌گیرد
ARG REGISTRY=docker.mofid.dev
FROM docker.mofid.dev/library/python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Tehran \
    MPLCONFIGDIR=/tmp/matplotlib

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# فونت فارسی برای تصویر گزارش
ADD https://raw.githubusercontent.com/rastikerdar/vazirmatn/v33.003/fonts/ttf/Vazirmatn-Regular.ttf \
    /usr/share/fonts/truetype/vazirmatn/Vazirmatn-Regular.ttf
RUN chmod 644 /usr/share/fonts/truetype/vazirmatn/Vazirmatn-Regular.ttf

COPY app ./app

RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p /app/output \
    && chown appuser:appuser /app/output
USER appuser

ENTRYPOINT ["python", "-m", "app"]
CMD ["collector"]
