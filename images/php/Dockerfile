# syntax=docker/dockerfile:1.7
# =============================================================================
# Multica Runtime — php
# =============================================================================
# PHP 8.2/8.3/8.4 side by side + Composer + Laravel installer, with MariaDB, PostgreSQL and Redis
# running *inside the container* (ephemeral, one set per runtime).
#
# Everything runs as the non-root `runner` user. The database data directories
# live under /tmp, so they are recreated on every container start and never
# leak state between tasks.
#
# `php` is a dispatcher that picks the version from MULTICA_PHP_VERSION or the
# nearest .php-version, per call. See switch-php.sh.
# =============================================================================

ARG BASE_IMAGE=multica-runtime:base
FROM ${BASE_IMAGE}

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ARG IMAGE_VERSION=dev

LABEL org.opencontainers.image.title="Multica Runtime (php)" \
      org.opencontainers.image.version="${IMAGE_VERSION}"

ENV MULTICA_IMAGE_VARIANT=php \
    MULTICA_IMAGE_VERSION="${IMAGE_VERSION}" \
    COMPOSER_HOME=/home/runner/.config/composer \
    PATH="/home/runner/.config/composer/vendor/bin:${PATH}"

USER root

# PHP_MIN_VERSIONS lists one security floor per installed version, e.g.
# "8.2.36 8.3.37 8.4.27" installs 8.2, 8.3 and 8.4 side by side (sury.org builds
# for Debian). The build fails if apt resolves anything older than a floor.
ARG PHP_MIN_VERSIONS
ARG PHP_DEFAULT
COPY php-dispatch.sh /usr/local/bin/php
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends gnupg unzip; \
    curl -fsSL https://packages.sury.org/php/apt.gpg -o /tmp/sury.gpg; \
    gpg --show-keys --with-colons /tmp/sury.gpg | grep -qx 'fpr:::::::::15058500A0235D97F5D10063B188E2B695BD4743:' \
        || { echo "unexpected sury.org signing key" >&2; exit 1; }; \
    mv /tmp/sury.gpg /usr/share/keyrings/sury-php.gpg; \
    . /etc/os-release; \
    echo "deb [signed-by=/usr/share/keyrings/sury-php.gpg] https://packages.sury.org/php/ ${VERSION_CODENAME} main" \
        > /etc/apt/sources.list.d/sury-php.list; \
    apt-get update; \
    for min in ${PHP_MIN_VERSIONS}; do \
        v="${min%.*}"; \
        apt-get install -y --no-install-recommends \
            "php${v}-cli" "php${v}-common" "php${v}-curl" "php${v}-mbstring" \
            "php${v}-xml" "php${v}-zip" "php${v}-bcmath" "php${v}-gd" \
            "php${v}-intl" "php${v}-mysql" "php${v}-pgsql" "php${v}-redis" \
            "php${v}-sqlite3" "php${v}-opcache"; \
        "php${v}" -r "exit(version_compare(PHP_VERSION, '${min}', '<') ? 1 : 0);" \
            || { echo "PHP ${v} older than ${min}" >&2; exit 1; }; \
        "php${v}" --version | head -n1; \
    done; \
    [ -x "/usr/bin/php${PHP_DEFAULT}" ] || { echo "PHP_DEFAULT ${PHP_DEFAULT} is not in PHP_MIN_VERSIONS" >&2; exit 1; }; \
    update-alternatives --set php "/usr/bin/php${PHP_DEFAULT}"; \
    mkdir -p /etc/multica; \
    echo "${PHP_DEFAULT}" > /etc/multica/php-default; \
    chmod 0755 /usr/local/bin/php; \
    rm -rf /var/lib/apt/lists/*; \
    php --version | head -n1

# --- Composer (installer signature verified) --------------------------------
RUN set -eux; \
    expected="$(curl -fsSL https://composer.github.io/installer.sig)"; \
    curl -fsSL https://getcomposer.org/installer -o /tmp/composer-setup.php; \
    actual="$(php -r 'echo hash_file("sha384", "/tmp/composer-setup.php");')"; \
    [ "$expected" = "$actual" ] || { echo "composer installer signature mismatch" >&2; exit 1; }; \
    php /tmp/composer-setup.php --install-dir=/usr/local/bin --filename=composer; \
    rm -f /tmp/composer-setup.php; \
    composer --version

# --- Embedded database servers ----------------------------------------------
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        mariadb-server \
        postgresql \
        redis-server; \
    rm -rf /var/lib/apt/lists/*

# --- Laravel installer (as runner, in the runner's composer home) -----------
# The base image may leave ~/.config root-owned; create the composer home as
# root and hand it over before dropping privileges for the install.
USER root
RUN set -eux; \
    mkdir -p "$COMPOSER_HOME"; \
    chown -R runner:runner /home/runner/.config

USER runner
RUN set -eux; \
    composer global require laravel/installer --no-interaction --no-progress; \
    laravel --version 2>/dev/null | head -n1 || true

USER root

COPY start-databases.sh /usr/local/bin/multica-start-databases
COPY variant-entrypoint.sh /usr/local/bin/multica-variant-entrypoint
COPY switch-php.sh /usr/local/bin/switch-php
COPY db-info.sh /usr/local/bin/db-info
RUN chmod 0755 /usr/local/bin/multica-start-databases /usr/local/bin/multica-variant-entrypoint \
        /usr/local/bin/switch-php /usr/local/bin/db-info; \
    switch-php list

# Databases bind 127.0.0.1; no port is published. EXPOSE is intentionally absent:
# the runtime has no inbound surface.

USER runner
WORKDIR /home/runner

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/multica-variant-entrypoint"]
