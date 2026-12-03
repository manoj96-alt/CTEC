# CDD-095 section 13.1: dedicated minimal image for the read-only database
# verification Job. Deliberately NOT the backend image: its digest changes
# only when verify_readonly.py, its spec, or these pinned dependencies change
# (each a governed source change), so the Azure Policy execution contract
# (section 13.5 E1) can pin one stable digest.
#
# Build context is this directory:
#   docker build -t <name> infra/azure/db-verify
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install \
        "psycopg[binary]==3.2.3" \
        "azure-identity==1.19.0" \
        "azure-storage-blob==12.24.0"

WORKDIR /app
COPY verify_readonly.py verify_spec_v1.json ./

RUN addgroup --system dbverify && adduser --system --ingroup dbverify dbverify
USER dbverify

ENTRYPOINT ["python", "/app/verify_readonly.py"]
