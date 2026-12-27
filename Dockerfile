FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -m genie && mkdir /storage && chown genie /storage
COPY *.py ./
COPY data ./data
COPY static ./static
ENV DB_PATH=/storage/twiggy.db
USER genie
EXPOSE 8000
CMD ["sh","-c","exec uvicorn app:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
