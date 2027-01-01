# The sandbox: OpenTofu, its providers, and one file of ProdLeash. Build it from the top of the repository.
# For other providers, change the list below and the target's `providers`.
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie
FROM --platform=$BUILDPLATFORM ${PYTHON_IMAGE} AS tools
ARG BUILDARCH TARGETARCH
ARG TOFU_VERSION=1.13.14
ARG AWS_PROVIDER_VERSION=6.75.0
WORKDIR /build
RUN apt-get update -qq && apt-get install -qq -y --no-install-recommends curl unzip ca-certificates
RUN set -eu; from="https://github.com/opentofu/opentofu/releases/download/v${TOFU_VERSION}"; \
    curl -fsSLO "$from/tofu_${TOFU_VERSION}_SHA256SUMS"; \
    for arch in "$BUILDARCH" "$TARGETARCH"; do \
      curl -fsSLO "$from/tofu_${TOFU_VERSION}_linux_${arch}.zip"; \
      unzip -qo "tofu_${TOFU_VERSION}_linux_${arch}.zip" tofu -d "$arch"; \
    done; \
    sha256sum --check --ignore-missing --strict "tofu_${TOFU_VERSION}_SHA256SUMS"
# OpenTofu downloads the provider here, once, and checks its signature.
RUN set -eu; printf 'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n      version = "%s"\n    }\n  }\n}\n' "$AWS_PROVIDER_VERSION" > main.tf; \
    "./$BUILDARCH/tofu" providers mirror "-platform=linux_${TARGETARCH}" /zips; \
    to="/providers/registry.opentofu.org/hashicorp/aws/${AWS_PROVIDER_VERSION}/linux_${TARGETARCH}"; \
    mkdir -p "$to"; \
    unzip -q /zips/registry.opentofu.org/hashicorp/aws/*.zip -d "$to"; \
    mv "$TARGETARCH/tofu" /usr/local/bin/tofu-for-target

FROM ${PYTHON_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TF_CLI_CONFIG_FILE=/srv/tofu.rc
COPY deploy/sandbox/requirements.txt /srv/
RUN pip install --no-cache-dir --disable-pip-version-check -r /srv/requirements.txt \
 && useradd --uid 10001 --no-create-home prodleash && install -d -o 10001 /work /run/sandbox
COPY --from=tools /usr/local/bin/tofu-for-target /usr/local/bin/tofu
COPY --from=tools /providers /providers
COPY deploy/sandbox/tofu.rc prodleash/terraform/sandbox.py /srv/
USER 10001
ENTRYPOINT ["python", "/srv/sandbox.py", "/run/sandbox/socket"]
