FROM ubuntu:24.04

LABEL org.opencontainers.image.title="Steam Save Finder" \
      org.opencontainers.image.description="List installed Steam and non-Steam games across drives, jump to save files, back up/restore, and transfer saves" \
      org.opencontainers.image.source="https://github.com/itachi1621/SteamSaveFinder" \
      org.opencontainers.image.authors="itachi1621" \
      org.opencontainers.image.licenses="MIT"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    GSK_RENDERER=gl

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-gi \
    python3-gi-cairo \
    python3-yaml \
    gir1.2-gtk-4.0 \
    gir1.2-adw-1 \
    gir1.2-gdkpixbuf-2.0 \
    adwaita-icon-theme \
    hicolor-icon-theme \
    librsvg2-common \
    libgl1 \
    libegl1 \
    libgl1-mesa-dri \
    fonts-dejavu-core \
    xdg-utils \
    dbus-x11 \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY steam-save-finder ./steam-save-finder
COPY steam_save_finder ./steam_save_finder
COPY assets ./assets

RUN chmod +x /app/steam-save-finder \
    && mkdir -p /usr/share/icons/hicolor/scalable/apps /usr/share/icons/hicolor/256x256/apps \
    && cp /app/assets/icons/hicolor/scalable/apps/io.github.steamsavefinder.SteamSaveFinder.svg \
          /usr/share/icons/hicolor/scalable/apps/ \
    && cp /app/assets/icons/hicolor/256x256/apps/io.github.steamsavefinder.SteamSaveFinder.png \
          /usr/share/icons/hicolor/256x256/apps/ \
    && gtk-update-icon-cache -f -t /usr/share/icons/hicolor || true

ENTRYPOINT ["/app/steam-save-finder"]
