# Solver image for the VelaPay v4 migration task. Only the initial workspace is copied;
# tests/, solution/, verifier/, reports/ and docs/ never enter the image.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 PYTHONUNBUFFERED=1
WORKDIR /workspace
COPY environment/ /workspace/
RUN python -c "import sqlite3, decimal, json; print('sqlite', sqlite3.sqlite_version)"
CMD ["sleep", "infinity"]
