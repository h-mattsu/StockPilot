FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

RUN install -d -m 700 -o vscode -g vscode /home/vscode/.codex \
    /home/vscode/.claude /home/vscode/.claude/projects \
    /home/vscode/.claude/projects/-workspaces-StockPilot

# The Python workspace does not use the Yarn repository bundled with the base image.
RUN rm -f /etc/apt/sources.list.d/yarn.list

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

COPY requirements.txt /tmp/stockpilot-requirements.txt
RUN /opt/venv/bin/python -m pip install --no-cache-dir -r /tmp/stockpilot-requirements.txt \
    && chown -R vscode:vscode /opt/venv
