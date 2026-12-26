FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn \
    && playwright install --with-deps chromium
COPY . .
CMD gunicorn --bind 0.0.0.0:${PORT:-10000} --threads 2 --timeout 300 app:app
