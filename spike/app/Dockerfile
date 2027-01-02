# Trial only (spike #648): the 0.1.0rc4 image with the trial routes.
FROM ghcr.io/boardtape/boardtape:0.1.0rc4@sha256:151d319f9a9de141bf74b4c54a72060c23c5d93a4f32e32f081516349c15bcd0
COPY trial_audio.py /opt/boardtape/venv/lib/python3.12/site-packages/boardtape/api/v1/trial_audio.py
COPY trial_static/ /opt/boardtape/venv/lib/python3.12/site-packages/boardtape/api/v1/trial_static/
COPY v1_init.py /opt/boardtape/venv/lib/python3.12/site-packages/boardtape/api/v1/__init__.py
COPY audio/ /opt/trial-audio/
COPY trial-entry /usr/local/bin/trial-entry
USER root
RUN chmod 0755 /usr/local/bin/trial-entry && chmod -R a+rX /opt/trial-audio
ENV BOARDTAPE__HOME_ASSISTANT__ENABLED=true BOARDTAPE__IMPORTS__ROOTS='["/opt/trial-audio"]'
ENTRYPOINT ["tini", "-g", "-e", "143", "--", "/usr/local/bin/trial-entry"]
CMD ["boardtape", "serve"]
