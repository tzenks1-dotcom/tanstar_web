FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV TANSTAR_DB_PATH=/data/tanstar.db
ENV TANSTAR_UPLOAD_DIR=/data/uploads
EXPOSE 8000
CMD ["gunicorn", "--worker-class", "gthread", "--threads", "100", "-w", "1", "--bind", "0.0.0.0:8000", "app:app"]
