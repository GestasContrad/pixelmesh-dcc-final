FROM python:3.12-slim

WORKDIR /app

COPY functions ./functions

ENV PYTHONPATH=/app
EXPOSE 8080

CMD ["python", "-m", "functions.local_runner"]