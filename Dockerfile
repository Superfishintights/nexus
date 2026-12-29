# syntax=docker/dockerfile:1.4
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 NEXUS_HTTP_HOST=0.0.0.0 NEXUS_HTTP_PORT=8000 NEXUS_HTTP_PATH=/mcp
ENV NEXUS_CATALOG_IMMUTABLE=1
WORKDIR /app
COPY requirements-runtime.txt /requirements-runtime.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install -c /requirements-runtime.txt 'fastmcp[code-mode]==4.2.8' 'mcp==2.3.0' 'pydantic-monty==1.7.0'
RUN --mount=type=bind,source=nexus,target=/src/nexus,rw \
    --mount=type=cache,target=/root/.cache/pip \
    pip install -c /requirements-runtime.txt '/src/nexus[scoped]' \
    && pip check && python -m nexus.selftest \
    && useradd --create-home --shell /usr/sbin/nologin nexus
EXPOSE 8000
CMD ["python", "-m", "nexus.http_server"]

FROM base AS selected
ARG NEXUS_PACKS
ENV NEXUS_TOOL_PACKAGES=${NEXUS_PACKS}
RUN --mount=type=bind,source=tool_packs,target=/packs,rw \
    --mount=type=bind,source=scripts/install_docker_packs.py,target=/install.py \
    --mount=type=cache,target=/root/.cache/pip \
    python -I /install.py
USER nexus

# Only the Vaultwarden and full targets depend on Node and the Bitwarden CLI.
FROM node:22-bookworm-slim AS bitwarden_cli
RUN npm install --global @bitwarden/cli@2025.12.1
FROM base AS with-bw
COPY --from=bitwarden_cli /usr/local/bin/node /usr/local/bin/node
COPY --from=bitwarden_cli /usr/local/lib/node_modules/@bitwarden/cli /usr/local/lib/node_modules/@bitwarden/cli
RUN ln -s ../lib/node_modules/@bitwarden/cli/build/bw.js /usr/local/bin/bw

FROM with-bw AS selected-vault
ARG NEXUS_PACKS
ENV NEXUS_TOOL_PACKAGES=${NEXUS_PACKS}
RUN --mount=type=bind,source=tool_packs,target=/packs,rw \
    --mount=type=bind,source=scripts/install_docker_packs.py,target=/install.py \
    --mount=type=cache,target=/root/.cache/pip \
    python -I /install.py
USER nexus

FROM with-bw AS full
ENV NEXUS_TOOL_PACKAGES=nexus_tools_agent_memory,nexus_tools_audiobookshelf,nexus_tools_bazarr,nexus_tools_jira,nexus_tools_n8n,nexus_tools_nzbget,nexus_tools_playtomic,nexus_tools_portainer,nexus_tools_prowlarr,nexus_tools_qbittorrent,nexus_tools_radarr,nexus_tools_sabnzbd,nexus_tools_sonarr,nexus_tools_starling,nexus_tools_tautulli,nexus_tools_vaultwarden,nexus_tools_waha,nexus_tools_google_calendar,nexus_tools_google_docs,nexus_tools_google_drive,nexus_tools_google_forms,nexus_tools_google_gmail,nexus_tools_google_people,nexus_tools_google_script,nexus_tools_google_sheets,nexus_tools_google_slides,nexus_tools_google_tasks,nexus_tools_vikunja,nexus_tools_ticktick,nexus_tools_chaptarr,nexus_tools_whatsapp_archive,nexus_tools_messenger_archive,nexus_tools_chat_history,nexus_tools_matchi,nexus_tools_homeassistant,nexus_tools_phone_notifications,nexus_tools_gocardless,nexus_tools_karakeep,nexus_tools_web,nexus_tools_gramps
ENV NEXUS_POOLED_READ_TOOLS=chaptarr.get_api_schema,chaptarr.get_api_operation,sonarr.get_system_status,radarr.get_system_status,agent_memory.get_health,agent_memory.get_ready
RUN --mount=type=bind,source=tool_packs,target=/packs,rw \
    --mount=type=bind,source=scripts/install_docker_packs.py,target=/install.py \
    --mount=type=cache,target=/root/.cache/pip \
    python -I /install.py
USER nexus

# Last stage is the default for an unqualified docker build.
FROM base AS core
USER nexus
