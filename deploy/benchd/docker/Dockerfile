FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /opt/hardware-tools
COPY . /opt/hardware-tools

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -e '.[benchd]'

EXPOSE 8787 8788

ENTRYPOINT ["hardware-tools", "benchd"]
CMD ["--host", "0.0.0.0", "--port", "8787", "--grpc-host", "0.0.0.0", "--grpc-port", "8788"]
