# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

# Spike #19. The same pinned Python image as deploy/docker/Dockerfile; the
# Supervisor's BUILD_FROM argument is ignored on purpose.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
COPY server.py app.js app.css frame-check.js /app/
USER 65534:65534
EXPOSE 8099
CMD ["python3", "-u", "/app/server.py"]
