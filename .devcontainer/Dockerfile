FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

RUN install -d -m 700 -o vscode -g vscode /home/vscode/.codex \
    /home/vscode/.claude /home/vscode/.claude/projects \
    /home/vscode/.claude/projects/-workspaces-StockPilot

# The Python workspace does not use the Yarn repository bundled with the base image.
RUN rm -f /etc/apt/sources.list.d/yarn.list

# SSH access from the Mac (docs/setup.md). Host keys are created at run time in a volume, never in the image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-server \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_*
COPY .devcontainer/sshd.conf /etc/ssh/sshd_config.d/stockpilot.conf
COPY --chmod=755 .devcontainer/start-sshd.sh /usr/local/sbin/start-sshd

# Codex CLI on PATH for SSH sessions. Kept outside ~/.codex, which a volume hides.
# To update, change the version and both checksums (listed on the GitHub release).
ARG CODEX_VERSION=0.178.0
RUN set -eu; \
    case "$(dpkg --print-architecture)" in \
      arm64) target=aarch64-unknown-linux-musl; sha=bff839b7a3e92e73b3258f3edf5c518ce2c14d25541430f1e74f8bbb2fcaeb5c ;; \
      amd64) target=x86_64-unknown-linux-musl; sha=493626d618ba486c9322d273f475d28ab55d45301c4827f148b702a39377a84d ;; \
      *) echo "unsupported architecture" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/codex.tar.gz "https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-package-${target}.tar.gz"; \
    echo "${sha}  /tmp/codex.tar.gz" | sha256sum -c -; \
    install -d /opt/codex; \
    tar -xzf /tmp/codex.tar.gz -C /opt/codex --no-same-owner; \
    rm /tmp/codex.tar.gz; \
    ln -s /opt/codex/bin/codex /usr/local/bin/codex; \
    codex --version

# Login shells reset PATH in profile.d/00-restore-env.sh; put the project's venv first again.
RUN echo 'export PATH="/opt/venv/bin:$PATH"' > /etc/profile.d/zz-stockpilot.sh

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

COPY requirements.txt /tmp/stockpilot-requirements.txt
RUN /opt/venv/bin/python -m pip install --no-cache-dir -r /tmp/stockpilot-requirements.txt \
    && chown -R vscode:vscode /opt/venv
