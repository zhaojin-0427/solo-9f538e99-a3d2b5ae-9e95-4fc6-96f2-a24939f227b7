FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY wsgi.py .

# 数据库放在挂载卷中，容器重建不丢记载
ENV DATABASE_PATH=/data/genealogy.sqlite3
RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 5000

# 2 worker × 4 线程：WAL 模式下读不阻塞写，满足核对期间查原谱
CMD ["gunicorn", "--bind", "0.0.0.0:5000", "--workers", "2", "--threads", "4", "--timeout", "60", "wsgi:app"]
