# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

# Spike #19. The same pinned Python image as deploy/docker/Dockerfile; the
# Supervisor's BUILD_FROM argument is ignored on purpose.
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
COPY server.py app.js app.css frame-check.js /app/
USER 65534:65534
EXPOSE 8099
CMD ["python3", "-u", "/app/server.py"]
