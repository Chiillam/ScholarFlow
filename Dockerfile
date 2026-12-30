FROM python:3.12-slim

WORKDIR /app

# Optional system OCR support (uncomment if you want scanned PDF OCR inside Docker)
# RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-chi-tra && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY . .

RUN mkdir -p /app/backend/data/pdfs /app/backend/data/backups

ENV SCHOLARFLOW_HOST=0.0.0.0
ENV SCHOLARFLOW_PORT=8000

EXPOSE 8000

CMD ["python", "run_server.py", "--host", "0.0.0.0", "--port", "8000", "--no-browser"]
