FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml ./
COPY requirements.lock ./
COPY src ./src
RUN pip install --no-cache-dir -r requirements.lock && pip install --no-cache-dir --no-deps . && useradd -m app && mkdir /data && chown app:app /data
USER app
ENV RAIL_DB_PATH=/data/rail.db
EXPOSE 8000
CMD ["uvicorn", "rail_tracker.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
