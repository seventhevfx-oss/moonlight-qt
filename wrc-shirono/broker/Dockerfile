FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY shirono_broker ./shirono_broker

RUN useradd --system --home /var/lib/shirono shirono && mkdir -p /var/lib/shirono && chown shirono /var/lib/shirono
USER shirono
ENV SHIRONO_DATABASE=/var/lib/shirono/shirono.db
VOLUME /var/lib/shirono
EXPOSE 8080

# Put a TLS-terminating reverse proxy (or --ssl-certfile/--ssl-keyfile) in front of this.
CMD ["uvicorn", "shirono_broker.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers"]
