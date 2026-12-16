FROM ghcr.io/home-assistant/base-python:3.14-alpine3.24

ARG BUILD_VERSION
ARG BUILD_ARCH
LABEL io.hass.type="addon" \
      io.hass.version="${BUILD_VERSION}" \
      io.hass.arch="${BUILD_ARCH}"

# paho-mqtt is pinned as the only extra runtime dependency.
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m pip install --no-cache-dir --break-system-packages -r /tmp/requirements.txt

WORKDIR /app
COPY app/ /app/
COPY rootfs/ /

RUN chmod 0755 /etc/services.d/brunner-sensors/run /etc/services.d/brunner-sensors/finish \
    && python3 -m compileall -q /app
