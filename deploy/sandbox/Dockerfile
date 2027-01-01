# The sandbox: OpenTofu, its providers, and one file of ProdLeash. Build it from the top of the repository.
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie
FROM ${PYTHON_IMAGE} AS tools
ARG TOFU_VERSION=1.13.14
ARG AWS_PROVIDER_VERSION=6.75.0
WORKDIR /build
RUN apt-get update -qq && apt-get install -qq -y --no-install-recommends curl unzip ca-certificates
RUN set -eu; arch="$(dpkg --print-architecture)"; \
    from="https://github.com/opentofu/opentofu/releases/download/v${TOFU_VERSION}"; \
    curl -fsSLO "$from/tofu_${TOFU_VERSION}_linux_${arch}.zip"; \
    curl -fsSLO "$from/tofu_${TOFU_VERSION}_SHA256SUMS"; \
    sha256sum --check --ignore-missing --strict "tofu_${TOFU_VERSION}_SHA256SUMS"; \
    unzip -q "tofu_${TOFU_VERSION}_linux_${arch}.zip" tofu -d /usr/local/bin
# OpenTofu downloads the provider here, once, and checks its signature.
RUN printf 'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n      version = "%s"\n    }\n  }\n}\n' "$AWS_PROVIDER_VERSION" > main.tf \
 && mkdir /providers && TF_PLUGIN_CACHE_DIR=/providers tofu init -input=false

FROM ${PYTHON_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TF_CLI_CONFIG_FILE=/srv/tofu.rc
COPY --from=tools /usr/local/bin/tofu /usr/local/bin/tofu
COPY --from=tools /providers /providers
COPY deploy/sandbox/tofu.rc prodleash/terraform/sandbox.py /srv/
RUN useradd --uid 10001 --no-create-home prodleash && install -d -o 10001 /work /run/sandbox
USER 10001
ENTRYPOINT ["python", "/srv/sandbox.py", "/run/sandbox/socket"]
