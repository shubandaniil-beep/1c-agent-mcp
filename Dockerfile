FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY projects.yaml .

# data/ (knowledge.db, projects/*.db) монтируется как volume — не копируем в образ,
# индекс собирается один раз на хосте/в build-стадии и переиспользуется.

ENV TRANSPORT=streamable-http
ENV HOST=0.0.0.0
ENV PORT=8765

EXPOSE 8765

CMD ["python3", "src/server.py"]
