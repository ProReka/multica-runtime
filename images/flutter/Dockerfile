# syntax=docker/dockerfile:1.7
# =============================================================================
# Multica Runtime — flutter
# =============================================================================
# Flutter stable (several versions side by side) + Dart + FVM, with the Android build toolchain (JDK 21 + Android SDK)
# so `flutter test`, `flutter build web` and `flutter build apk` work end to end.
#
# ARCH NOTE: Android build-tools are x86_64 binaries. An arm64 build still gives
# a working web/Linux Flutter image, but not `flutter build apk`. CI builds this
# variant for linux/amd64 only.
#
# `flutter` and `dart` are dispatchers that pick the SDK per call from
# MULTICA_FLUTTER_VERSION, .fvm/flutter_sdk, .flutter-version or .fvmrc.
# See switch-flutter.sh.
# =============================================================================

ARG BASE_IMAGE=multica-runtime:base
FROM ${BASE_IMAGE}

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ARG FLUTTER_VERSION
ARG FLUTTER_EXTRA_VERSIONS
ARG FVM_VERSION
ARG FVM_SHA256_AMD64
ARG FVM_SHA256_ARM64
ARG ANDROID_CMDLINE_TOOLS_VERSION
ARG ANDROID_PLATFORMS
ARG ANDROID_BUILD_TOOLS
ARG ANDROID_NDK_VERSION
ARG TARGETARCH
ARG IMAGE_VERSION=dev

LABEL org.opencontainers.image.title="Multica Runtime (flutter)" \
      org.opencontainers.image.version="${IMAGE_VERSION}"

ENV MULTICA_IMAGE_VARIANT=flutter \
    MULTICA_IMAGE_VERSION="${IMAGE_VERSION}" \
    FLUTTER_ROOT=/opt/flutter \
    JAVA_HOME=/opt/java \
    ANDROID_HOME=/opt/android-sdk \
    ANDROID_SDK_ROOT=/opt/android-sdk \
    ANDROID_USER_HOME=/home/runner/.android \
    GRADLE_USER_HOME=/home/runner/.gradle \
    PATH="/opt/java/bin:/opt/android-sdk/cmdline-tools/latest/bin:/opt/android-sdk/platform-tools:${PATH}"

USER root

# --- System dependencies + JDK ----------------------------------------------
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        clang \
        cmake \
        ninja-build \
        pkg-config \
        libgtk-3-dev \
        libunwind-dev \
        fonts-noto-color-emoji \
        openjdk-21-jdk-headless; \
    rm -rf /var/lib/apt/lists/*; \
    ln -s "$(dirname "$(dirname "$(readlink -f "$(command -v javac)")")")" /opt/java; \
    java -version

# --- Android SDK (amd64 only) ------------------------------------------------
RUN set -eux; \
    case "${TARGETARCH:-$(dpkg --print-architecture)}" in \
        amd64) android_arch="amd64" ;; \
        arm64) android_arch="arm64" ;; \
        *) echo "unsupported arch: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    if [ "$android_arch" != "amd64" ]; then \
        echo "WARN: arch=${android_arch} — skipping Android SDK (build-tools are x86_64-only)."; \
        echo "      Flutter web/Linux work; 'flutter build apk' does not."; \
        exit 0; \
    fi; \
    url="https://dl.google.com/android/repository/commandlinetools-linux-${ANDROID_CMDLINE_TOOLS_VERSION}_latest.zip"; \
    echo "Downloading ${url}"; \
    mkdir -p "${ANDROID_HOME}/cmdline-tools"; \
    curl -fsSL "$url" -o /tmp/cmdline-tools.zip; \
    unzip -q /tmp/cmdline-tools.zip -d /tmp/cmdline-tools; \
    mv /tmp/cmdline-tools/cmdline-tools "${ANDROID_HOME}/cmdline-tools/latest"; \
    rm -rf /tmp/cmdline-tools.zip /tmp/cmdline-tools; \
    yes | sdkmanager --licenses >/dev/null || true; \
    sdkmanager --install "platform-tools" ${ANDROID_PLATFORMS} ${ANDROID_BUILD_TOOLS} >/dev/null; \
    if [ -n "${ANDROID_NDK_VERSION}" ]; then \
        sdkmanager --install "ndk;${ANDROID_NDK_VERSION}" >/dev/null; \
    fi; \
    rm -rf /root/.android; \
    chown -R runner:runner "${ANDROID_HOME}"; \
    sdkmanager --list_installed

# --- Flutter SDKs (side by side) -------------------------------------------
# One SDK per /opt/flutter-<ver>; /opt/flutter points at the default. Download,
# precache and chown happen in this one layer so the SDKs are not copied twice.
RUN set -eux; \
    for v in ${FLUTTER_VERSION} ${FLUTTER_EXTRA_VERSIONS}; do \
        [ -d "/opt/flutter-${v}" ] && continue; \
        url="https://storage.googleapis.com/flutter_infra_release/releases/stable/linux/flutter_linux_${v}-stable.tar.xz"; \
        echo "Downloading ${url}"; \
        curl -fsSL "$url" -o /tmp/flutter.tar.xz; \
        mkdir /tmp/flutter; \
        tar -xJf /tmp/flutter.tar.xz -C /tmp/flutter; \
        mv /tmp/flutter/flutter "/opt/flutter-${v}"; \
        rm -rf /tmp/flutter /tmp/flutter.tar.xz; \
        git config --system --add safe.directory "/opt/flutter-${v}"; \
        fl="/opt/flutter-${v}/bin/flutter"; \
        "$fl" config --no-analytics >/dev/null; \
        "$fl" config --enable-web >/dev/null; \
        "$fl" config --enable-linux-desktop >/dev/null; \
        if [ -d "${ANDROID_HOME}/platform-tools" ]; then \
            "$fl" config --enable-android >/dev/null 2>&1 || true; \
            "$fl" config --android-sdk "${ANDROID_HOME}" >/dev/null 2>&1 || true; \
            "$fl" precache --web --linux --android >/dev/null 2>&1 || true; \
        else \
            "$fl" precache --web --linux >/dev/null 2>&1 || true; \
        fi; \
        "$fl" --version | head -n1; \
        chown -R runner:runner "/opt/flutter-${v}"; \
    done; \
    ln -sfn "/opt/flutter-${FLUTTER_VERSION}" /opt/flutter

# --- FVM (versions outside the prebaked set) ---------------------------------
RUN set -eux; \
    case "${TARGETARCH:-$(dpkg --print-architecture)}" in \
        amd64) arch=x64; sha="${FVM_SHA256_AMD64}" ;; \
        arm64) arch=arm64; sha="${FVM_SHA256_ARM64}" ;; \
        *) echo "unsupported arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSL "https://github.com/btwld/fvm/releases/download/${FVM_VERSION}/fvm-${FVM_VERSION}-linux-${arch}.tar.gz" \
        -o /tmp/fvm.tar.gz; \
    echo "${sha}  /tmp/fvm.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/fvm.tar.gz -C /opt; \
    rm -f /tmp/fvm.tar.gz; \
    ln -s /opt/fvm/fvm /usr/local/bin/fvm; \
    fvm --version

# --- Version dispatchers -----------------------------------------------------
COPY flutter-dispatch.sh /usr/local/bin/flutter
COPY switch-flutter.sh /usr/local/bin/switch-flutter
RUN set -eux; \
    chmod 0755 /usr/local/bin/flutter /usr/local/bin/switch-flutter; \
    ln -s flutter /usr/local/bin/dart; \
    HOME=/home/runner switch-flutter list

# --- Gradle defaults ---------------------------------------------------------
RUN set -eux; \
    mkdir -p "${GRADLE_USER_HOME}" "${ANDROID_USER_HOME}"; \
    printf '%s\n' \
        'org.gradle.jvmargs=-XX:MaxRAMPercentage=60 -XX:+UseContainerSupport' \
        'org.gradle.parallel=true' \
        'org.gradle.caching=true' \
        > "${GRADLE_USER_HOME}/gradle.properties"; \
    chown -R runner:runner "${GRADLE_USER_HOME}" "${ANDROID_USER_HOME}"

USER runner
WORKDIR /home/runner

# Base ENTRYPOINT (tini → multica-entrypoint) is inherited.
