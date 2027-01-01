# The gateway, the Terraform planner, the executors and the agent's MCP connection. Which one it is depends on the command.
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie
FROM ${PYTHON_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt \
 && apt-get update -qq && apt-get install -qq -y --no-install-recommends git && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --no-create-home prodleash
COPY prodleash/ prodleash/
USER 10001
ENTRYPOINT ["python", "-m", "prodleash"]
CMD ["--help"]
