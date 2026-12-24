# syntax=docker/dockerfile:1.7
# =============================================================================
# Multica Runtime — full
# =============================================================================
# One image bundling every variant (node, php, python, go, flutter, devops,
# qa, design) on top of base. Used by the Tencent AI cluster (ai-2) where a
# single local image must serve all agent runtimes.
#
# Built by scripts/build.sh (VARIANTS includes full). Requires every other
# variant to have been pushed to the registry first — CI does this
# automatically because variants are built sequentially and full is last.
# =============================================================================

ARG BASE_IMAGE=multica-runtime:base
FROM ${BASE_IMAGE} AS base

FROM ghcr.io/proreka/multica-runtime:node AS node
FROM ghcr.io/proreka/multica-runtime:php AS php
FROM ghcr.io/proreka/multica-runtime:python AS python
FROM ghcr.io/proreka/multica-runtime:go AS go
FROM ghcr.io/proreka/multica-runtime:flutter AS flutter
FROM ghcr.io/proreka/multica-runtime:devops AS devops
FROM ghcr.io/proreka/multica-runtime:qa AS qa
FROM ghcr.io/proreka/multica-runtime:design AS design

FROM base AS final

ARG IMAGE_VERSION=dev

LABEL org.opencontainers.image.title="Multica Runtime (full)" \
      org.opencontainers.image.description="All variants in one image" \
      org.opencontainers.image.source="https://github.com/ProReka/multica-runtime" \
      org.opencontainers.image.url="https://github.com/ProReka/multica-runtime" \
      org.opencontainers.image.documentation="https://github.com/ProReka/multica-runtime/tree/main/docs" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${IMAGE_VERSION}"

ENV MULTICA_IMAGE_VARIANT=full \
    MULTICA_IMAGE_VERSION="${IMAGE_VERSION}"

USER root

# Merge every variant's /usr/local into one image. Later variants overwrite
# earlier ones on path collisions, which is intentional: the last listed
# variant wins for shared tool names.
COPY --from=node /usr/local /usr/local
COPY --from=php /usr/local /usr/local
COPY --from=python /usr/local /usr/local
COPY --from=go /usr/local /usr/local
COPY --from=flutter /usr/local /usr/local
COPY --from=devops /usr/local /usr/local
COPY --from=qa /usr/local /usr/local
COPY --from=design /usr/local /usr/local

USER runner
WORKDIR /home/runner

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/multica-entrypoint"]
