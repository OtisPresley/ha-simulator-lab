FROM python:3.12-slim

RUN apt-get update -y && \
    apt-get install -y --no-install-recommends iproute2 && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY simulators /app/simulators
RUN mkdir -p /state /snapshots

EXPOSE 8099
CMD ["python3", "-m", "simulators.orchestrator"]
