FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 support
COPY support support
COPY _DB/ecommerce.db _DB/ecommerce.db
COPY _KB _KB
USER support
CMD ["uvicorn", "support.agent_api:application", "--host", "0.0.0.0", "--no-access-log"]
