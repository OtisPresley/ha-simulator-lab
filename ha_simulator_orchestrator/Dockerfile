FROM python:3.12-alpine

WORKDIR /app
COPY simulators /app/simulators
COPY ha_simulator_orchestrator/run.sh /run.sh
RUN chmod +x /run.sh && mkdir -p /data/state /data/snapshots

EXPOSE 8099
CMD ["/run.sh"]
