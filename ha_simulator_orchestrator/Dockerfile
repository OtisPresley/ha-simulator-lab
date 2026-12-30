FROM python:3.12-alpine

RUN apk add --no-cache openssl && \
    pip install --no-cache-dir \
      "pysnmp>=7.1.0" \
      "cryptography>=42.0.0"

WORKDIR /app
COPY simulators /app/simulators
COPY ha_simulator_orchestrator/run.sh /run.sh
RUN chmod +x /run.sh && mkdir -p /data/state /data/snapshots

EXPOSE 8099
CMD ["/run.sh"]
