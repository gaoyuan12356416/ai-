FROM debian:trixie-slim
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get -o Acquire::Retries=3 update \
 && apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
    python3 qemu-system-x86 qemu-system-gui qemu-utils seabios \
    xorriso mtools dosfstools wimtools p7zip-full openssl \
    tigervnc-standalone-server tigervnc-tools x11-utils socat \
    fonts-dejavu-core xfonts-base xauth libvte-2.91-0 \
 && qemu-system-x86_64 --version && qemu-system-x86_64 -display help \
 && command -v Xtigervnc && command -v tigervncpasswd \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 10001 desktop \
 && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin desktop
USER 10001:10001
ENV DISPLAY=:1 HOME=/tmp
WORKDIR /tmp
