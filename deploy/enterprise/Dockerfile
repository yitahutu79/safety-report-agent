FROM python:3.13-slim-bookworm AS cad
ARG LIBREDWG_VERSION=0.15
RUN apt-get update && apt-get install -y --no-install-recommends build-essential curl ca-certificates xz-utils pkg-config && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://ftp.gnu.org/gnu/libredwg/libredwg-${LIBREDWG_VERSION}.tar.xz -o /tmp/cad.tar.xz && tar -xf /tmp/cad.tar.xz -C /tmp && cd /tmp/libredwg-${LIBREDWG_VERSION} && ./configure --prefix=/opt/libredwg --disable-bindings --disable-shared && make -j2 && make install && cp COPYING /opt/libredwg/COPYING && cp /tmp/cad.tar.xz /opt/libredwg/source.tar.xz
FROM python:3.13-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libreoffice ffmpeg fonts-noto-cjk libcairo2 ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=cad /opt/libredwg /opt/libredwg
ENV PATH=/opt/libredwg/bin:$PATH HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp/enterprise-home
WORKDIR /app
COPY requirements-enterprise.txt .
COPY deploy/enterprise/constraints-20261211.txt ./constraints.txt
RUN pip install --no-cache-dir -r requirements-enterprise.txt -c constraints.txt
COPY safety_report ./safety_report
COPY web ./web
RUN groupadd -g 10001 enterprise && useradd -u 10001 -g enterprise -M enterprise
USER 10001:10001
EXPOSE 8871
ENTRYPOINT ["python","-m","safety_report.enterprise_server"]
