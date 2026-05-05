FROM cloakhq/cloakbrowser:latest

USER root

# Add dumb-init (PID 1 signal forwarding + zombie reaping), x11vnc,
# openbox (lightweight window manager for resize/move/maximize),
# emoji fonts, and locale support
RUN apt-get update && apt-get install -y --no-install-recommends \
    dumb-init \
    x11vnc \
    openbox \
    fonts-noto-color-emoji \
    fontconfig \
    locales \
    && rm -rf /var/lib/apt/lists/*

# Generate and set a UTF-8 locale
RUN locale-gen en_US.UTF-8
ENV LANG=en_US.UTF-8 \
    LANGUAGE=en_US:en \
    LC_ALL=en_US.UTF-8

# Refresh font cache
RUN fc-cache -f -v

# Chrome user data directory for full profile persistence
RUN mkdir -p /data

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 9222 5900

ENTRYPOINT ["/usr/bin/dumb-init", "--"]
CMD ["/entrypoint.sh"]
