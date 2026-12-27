FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY berel_phone ./berel_phone
COPY static ./static
RUN useradd --create-home appuser
USER appuser
EXPOSE 8080
# Cloud Run sets $PORT; --proxy-headers lets X-Forwarded-* through from Google's front end.
CMD exec uvicorn berel_phone.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips="*"
