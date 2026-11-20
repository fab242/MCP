ARG BUILD_ARCH

# =============================================================================
# Build stage: OwnTone (AirPlay 2 sender) + go-librespot (Spotify Connect)
# Same Alpine release as the runtime image so shared-library versions match.
# =============================================================================
# golang:1.25-alpine3.22 (multi-arch index), pinned by digest
FROM docker.io/library/golang@sha256:65b4400aee0927412e9ed791a11893273a49d55df24841f7599660fb80dae464 AS build

ARG OWNTONE_VERSION=29.3
ARG OWNTONE_SHA256=aa0cbfc5651aa65776a8bd2112c9e0a904b2185c837900d3f6494b9ec6e8c547
# go-librespot v0.9.1, pinned by commit
ARG GLR_COMMIT=0bfba4ff247e6bea2c27df9954053ca454a06df5

RUN apk add --no-cache \
      build-base pkgconf gperf bison flex git curl xz pax-utils \
      confuse-dev curl-dev libsodium-dev libxml2-dev sqlite-dev zlib-dev \
      libevent-dev json-c-dev libplist-dev ffmpeg-dev avahi-dev \
      libunistring-dev util-linux-dev libgcrypt-dev protobuf-c-dev gettext-dev \
      alsa-lib-dev libogg-dev libvorbis-dev flac-dev mpg123-dev

# --- OwnTone ------------------------------------------------------------------
RUN curl -fsSL -o /tmp/owntone.tar.xz \
      "https://github.com/owntone/owntone-server/releases/download/${OWNTONE_VERSION}/owntone-${OWNTONE_VERSION}.tar.xz" \
 && echo "${OWNTONE_SHA256}  /tmp/owntone.tar.xz" | sha256sum -c - \
 && mkdir -p /src/owntone \
 && tar xf /tmp/owntone.tar.xz -C /src/owntone --strip-components=1 \
 && cd /src/owntone \
 && ./configure \
      --prefix=/usr --sysconfdir=/etc --localstatedir=/var \
      --disable-spotify --disable-lastfm --disable-mpd --disable-webinterface \
      --disable-install-user --disable-install-systemd --disable-install-conf-file \
      --without-alsa --without-pulseaudio --without-libwebsockets --with-avahi \
 && make -j"$(nproc)" \
 && make DESTDIR=/out install \
 && rm -rf /out/usr/share/doc /out/usr/share/man /out/usr/include /out/var /out/usr/lib/owntone/*.la /out/etc \
 && mkdir -p /out/usr/share/owntone/htdocs

# --- go-librespot -------------------------------------------------------------
RUN git init -q /src/go-librespot \
 && cd /src/go-librespot \
 && git fetch -q --depth 1 https://github.com/devgianlu/go-librespot "${GLR_COMMIT}" \
 && git -c advice.detachedHead=false checkout -q FETCH_HEAD \
 && test "$(git rev-parse HEAD)" = "${GLR_COMMIT}" \
 && CGO_ENABLED=1 go build -trimpath -ldflags "-s -w" -o /out/usr/bin/go-librespot ./cmd/daemon

# --- flex-eq: 6-band equalizer between go-librespot and OwnTone -----------------
COPY eq /src/eq
RUN gcc -O2 -Wall -Werror -o /out/usr/bin/flex-eq /src/eq/flexeq.c -lm

# --- runtime dependencies as apk "so:" providers -------------------------------
RUN scanelf --needed --nobanner --format '%n#p' --recursive /out \
      | tr ',' '\n' | sort -u \
      | awk 'system("[ -e /out/usr/lib/owntone/" $1 " ]") == 0 { next } { print "so:" $1 }' \
      > /runtime-deps.txt \
 && cat /runtime-deps.txt

# =============================================================================
# Runtime: Home Assistant base 3.22 per architecture, pinned by digest (same pins as build.yaml)
# =============================================================================
FROM ghcr.io/home-assistant/aarch64-base@sha256:5f647e139079ca3d004d4e8e90495c1f77e97dcf533d0db4d62656ad66d8de1f AS base-aarch64
FROM ghcr.io/home-assistant/amd64-base@sha256:1967b25b597a43fa46ce3eef5267b525e946d559d0b397c60af717dde15a2696 AS base-amd64
FROM base-${BUILD_ARCH}

COPY --from=build /runtime-deps.txt /tmp/runtime-deps.txt
RUN apk add --no-cache python3 py3-aiohttp avahi dbus ffmpeg $(cat /tmp/runtime-deps.txt) \
 && { addgroup -S owntone 2>/dev/null || true; } \
 && { adduser -S -D -H -h /var/empty -G owntone owntone 2>/dev/null || true; } \
 && rm -f /tmp/runtime-deps.txt /etc/avahi/services/*.service

COPY --from=build /out/ /
COPY rootfs /

RUN find /etc/s6-overlay/s6-rc.d -name run -exec chmod +x {} + \
 && chmod +x /etc/s6-overlay/s6-rc.d/init-flex/up-script \
 && (/usr/sbin/owntone -v || true) \
 && test -x /usr/bin/go-librespot \
 && test -x /usr/bin/flex-eq \
 && ffmpeg -hide_banner -encoders > /tmp/ffenc 2>/dev/null \
 && grep -q libmp3lame /tmp/ffenc && rm -f /tmp/ffenc \
 && python3 -c "import aiohttp; print('aiohttp', aiohttp.__version__)"
