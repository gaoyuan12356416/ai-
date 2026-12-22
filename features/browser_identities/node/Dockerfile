FROM debian:bookworm-slim
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
# Install Chrome through Google's signed apt repository. Deployment pins the
# resulting image by ID when starting each profile and its matching relay.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
 && curl -fsSL --retry 3 https://dl.google.com/linux/linux_signing_key.pub -o /etc/apt/keyrings/chrome.asc \
 && echo 'deb [arch=amd64 signed-by=/etc/apt/keyrings/chrome.asc] https://dl.google.com/linux/chrome/deb/ stable main' > /etc/apt/sources.list.d/google-chrome.list \
 && apt-get update && apt-get install -y --no-install-recommends \
    google-chrome-stable tigervnc-standalone-server tigervnc-tools \
    openbox dbus-daemon socat python3 x11-utils fonts-noto-cjk fonts-noto-color-emoji \
 && google-chrome-stable --version && command -v Xtigervnc && command -v tigervncpasswd \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 10001 browser \
 && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin browser
WORKDIR /opt/browser
COPY desktop.py relay.py openbox.xml ./
RUN chmod 0755 /opt/browser && chmod 0644 desktop.py relay.py openbox.xml
USER 10001:10001
ENV DISPLAY=:1 HOME=/home/browser
CMD ["python3", "/opt/browser/desktop.py"]
