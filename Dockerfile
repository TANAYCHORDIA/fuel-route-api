FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY config/ config/
COPY routing/ routing/
COPY data/ data/
COPY manage.py .
ENV DJANGO_DEBUG=0
EXPOSE 8000
USER 10001:10001
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000"]
