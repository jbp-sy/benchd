FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY . /opt/benchd
WORKDIR /opt/benchd

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -e .

EXPOSE 8787 8788

ENTRYPOINT ["benchd"]
CMD ["--host", "0.0.0.0", "--port", "8787", "--grpc-host", "0.0.0.0", "--grpc-port", "8788"]
