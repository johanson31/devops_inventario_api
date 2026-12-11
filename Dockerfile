# =============================================================================
# Imagen multi-etapa de netdevops
#   builder  -> compila dependencias en entornos virtuales (con compiladores)
#   test     -> ejecuta las pruebas; `docker build --target test` falla si fallan
#   runtime  -> imagen final mínima: solo Python + venv + código, usuario no-root
#   ansible  -> runtime + ansible-core y colecciones Cisco para los playbooks
# Los compiladores y cabeceras de la etapa builder NUNCA llegan a runtime:
# menos tamaño y menos superficie de ataque (menos paquetes = menos CVE).
# =============================================================================
ARG PYTHON_IMAGE=python:3.12-slim-bookworm

# ---------------------------------------------------------------- base común
FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
# Parches de seguridad de Debian sobre la imagen base (Trivy bloquea HIGH/CRITICAL con
# corrección disponible, p. ej. util-linux CVE-2026-53613)
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --upgrade "setuptools>=78.1.1"   # CVE-2025-47273 en el setuptools de la imagen base

# ---------------------------------------------------------------- builder
FROM base AS builder
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential libffi-dev \
 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-ansible.txt /build/
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade pip setuptools wheel \
 && /opt/venv/bin/pip install -r /build/requirements.txt
RUN python -m venv /opt/venv-ansible \
 && /opt/venv-ansible/bin/pip install --upgrade pip setuptools wheel \
 && /opt/venv-ansible/bin/pip install -r /build/requirements.txt -r /build/requirements-ansible.txt
COPY ansible/requirements.yml /build/
RUN /opt/venv-ansible/bin/ansible-galaxy collection install -r /build/requirements.yml \
      -p /opt/collections

# ---------------------------------------------------------------- test
FROM base AS test
COPY --from=builder /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /app
COPY . .
RUN pip install "pytest>=7" && python -m pytest -q

# ---------------------------------------------------------------- runtime
FROM base AS runtime
ARG VERSION=3.0.0
LABEL org.opencontainers.image.title="netdevops" \
      org.opencontainers.image.description="Automatización IOS-XE: RESTCONF, NETCONF, Webex y reportes" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/johanson31/devops_inventario_api"
RUN groupadd --system --gid 10001 netdevops \
 && useradd --system --uid 10001 --gid netdevops --home-dir /app --no-create-home \
            --shell /usr/sbin/nologin netdevops \
 && mkdir -p /app/reportes \
 && chown netdevops:netdevops /app/reportes
COPY --from=builder /opt/venv /opt/venv
# La imagen final no instala paquetes: se quita pip (su copia interna de setuptools 70.3.0
# tiene CVE-2025-47273) del sistema y del venv. Menos superficie de ataque.
RUN python -m pip uninstall -y pip \
 && /opt/venv/bin/python -m pip uninstall -y pip
WORKDIR /app
# Código de solo lectura para el usuario de la app (propietario root, permisos 755/644)
COPY netdevops/ ./netdevops/
ENV PATH=/opt/venv/bin:$PATH \
    NETDEVOPS_REPORTES=/app/reportes
USER 10001:10001
HEALTHCHECK --interval=60s --timeout=5s --retries=1 CMD ["python", "-m", "netdevops", "--version"]
ENTRYPOINT ["python", "-m", "netdevops"]
CMD ["--help"]

# ---------------------------------------------------------------- ansible
FROM runtime AS ansible
USER root
COPY --from=builder /opt/venv-ansible /opt/venv-ansible
COPY --from=builder /opt/collections /opt/collections
COPY ansible/ ./ansible/
ENV PATH=/opt/venv-ansible/bin:$PATH \
    ANSIBLE_COLLECTIONS_PATH=/opt/collections \
    ANSIBLE_CONFIG=/app/ansible/ansible.cfg \
    ANSIBLE_LOCAL_TEMP=/tmp/.ansible-local \
    ANSIBLE_REMOTE_TEMP=/tmp/.ansible-remote \
    HOME=/tmp
WORKDIR /app/ansible
USER 10001:10001
HEALTHCHECK NONE
ENTRYPOINT ["ansible-playbook"]
CMD ["--help"]
